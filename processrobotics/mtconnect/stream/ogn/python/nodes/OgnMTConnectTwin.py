"""
MTConnect Twin OmniGraph node.

Fetches a single MTConnect DataItem from the scene-scoped MTConnect stream
(owned by the isaacsim.mtconnect.stream extension), parses its value as a
{joint_name: position} mapping -- the same logic as the parse_mtconnect_enum
script node -- and drives the selected device articulation (robot, CNC, etc.)
using the Isaac Sim ArticulationController framework.

This single node replaces the previous combination of:
    MTConnect Stream Node  ->  Python script node  ->  Articulation Controller

OmniGraph core Python API:
  https://docs.omniverse.nvidia.com/kit/docs/omni.graph/latest/Overview.html
"""

import json
import traceback

import carb
import numpy as np

# ---------------------------------------------------------------------------
# Extension instance access (same import strategy as OgnIsaacsimMtconnectStreamPy)
# ---------------------------------------------------------------------------
_get_extension_instance = None


def _resolve_get_extension_instance():
    """Import get_extension_instance from the extension impl module, lazily."""
    global _get_extension_instance
    if _get_extension_instance is not None:
        return _get_extension_instance
    try:
        from isaacsim.mtconnect.stream.impl.extension import get_extension_instance
        _get_extension_instance = get_extension_instance
    except ImportError as e:
        carb.log_error(f"MTConnect Twin: could not import extension instance: {e}")
        _get_extension_instance = None
    return _get_extension_instance


def get_extension_instance():
    getter = _resolve_get_extension_instance()
    return getter() if getter is not None else None


# ---------------------------------------------------------------------------
# Parsing -- mirrors parse_mtconnect_enum.py, hardened against bad input
# ---------------------------------------------------------------------------
def parse_joint_mapping(value):
    """
    Parse an MTConnect DataItem value into a {joint_name: position} dict.

    Accepts:
      - a JSON / Python-dict-ish string:  "{'joint_1': 0.5, 'joint_2': -1.2}"
      - an already-parsed dict
    Returns an ordered dict (insertion order preserved) or None on failure.
    """
    if value is None:
        return None

    if isinstance(value, dict):
        data = value
    else:
        text = str(value).strip()
        if not text:
            return None
        # MTConnect/enum values often use single quotes -> make them JSON-valid
        try:
            data = json.loads(text.replace("'", '"'))
        except (json.JSONDecodeError, ValueError) as e:
            carb.log_warn(f"MTConnect Twin: failed to parse DataItem value as JSON: {e} (value={text[:120]!r})")
            return None

    if not isinstance(data, dict):
        carb.log_warn(f"MTConnect Twin: parsed DataItem value is not a mapping (got {type(data).__name__})")
        return None

    # Coerce positions to float, drop anything non-numeric
    parsed = {}
    for name, pos in data.items():
        try:
            parsed[str(name)] = float(pos)
        except (ValueError, TypeError):
            carb.log_warn(f"MTConnect Twin: joint '{name}' has non-numeric position {pos!r}; skipping")
    return parsed or None


class OgnMTConnectTwinInternalState:
    """Per-node state: caches the articulation handle and DOF name lookup."""

    def __init__(self):
        self.articulation = None
        self.resolved_path = None          # path the articulation was built from
        self.dof_index_by_name = {}        # joint name -> dof index
        self.warned_missing_joints = set()  # avoid log spam

    def reset(self):
        self.articulation = None
        self.resolved_path = None
        self.dof_index_by_name = {}
        self.warned_missing_joints = set()

    @staticmethod
    def _handle_is_live(art):
        """
        True only if the articulation's physics handle is valid against the
        CURRENT physics simulation view.

        Stopping the timeline destroys the physics sim view, which silently
        invalidates a previously-initialized handle. Reusing it then produces
        "Physics Simulation View is not created yet" warnings and no motion, so
        we must detect that and re-initialize.
        """
        if art is None:
            return False
        try:
            # SingleArticulation exposes this flag once initialize() has bound
            # it to a live physics view; it flips back to False on stop.
            if not getattr(art, "handles_initialized", False):
                return False
        except Exception:
            return False
        try:
            return bool(art.is_valid())
        except Exception:
            # Older wrappers may not have is_valid(); rely on handles_initialized.
            return True

    def ensure_articulation(self, prim_path):
        """
        Lazily build + initialize a SingleArticulation for prim_path.

        Articulation handles can only be acquired once physics is running, and
        they go stale when the timeline is stopped (the physics view is torn
        down). So we re-validate the cached handle every compute and rebuild it
        whenever the target changes OR the handle is no longer live.
        """
        if not prim_path:
            return None

        # Reuse only if same target AND the handle is still bound to a live view.
        if (
            self.articulation is not None
            and self.resolved_path == prim_path
            and self._handle_is_live(self.articulation)
        ):
            return self.articulation

        # Target changed, first build, or stale handle after a stop/restart.
        self.reset()
        try:
            # Isaac Sim 5.x location for the single-articulation wrapper.
            from isaacsim.core.prims import SingleArticulation
        except ImportError:
            # Older layouts expose it under core.articulations
            from isaacsim.core.api.articulations import Articulation as SingleArticulation

        try:
            art = SingleArticulation(prim_path=prim_path)
            # initialize() needs the physics sim to be running.
            art.initialize()
        except Exception as e:
            carb.log_warn(f"MTConnect Twin: articulation at '{prim_path}' not ready yet ({e}); will retry next tick")
            return None

        # Build joint-name -> dof-index map.
        try:
            dof_names = list(art.dof_names)
        except Exception:
            dof_names = []
        self.dof_index_by_name = {name: i for i, name in enumerate(dof_names)}
        self.articulation = art
        self.resolved_path = prim_path
        carb.log_info(f"MTConnect Twin: articulation ready at '{prim_path}' with {len(dof_names)} DOFs: {dof_names}")
        return art


class OgnMTConnectTwin:
    """The MTConnect Twin Ogn node."""

    @staticmethod
    def internal_state():
        return OgnMTConnectTwinInternalState()

    @staticmethod
    def _resolve_robot_path(db):
        """Read the articulation root from the Select Target relationship."""
        try:
            targets = db.inputs.targetPrim
            if targets is not None and len(targets) > 0:
                # OGN target attribute yields SdfPath-like objects
                return str(targets[0])
        except Exception:
            pass
        return ""

    @staticmethod
    def compute(db) -> bool:
        state = db.per_instance_state

        # Default outputs
        db.outputs.jointNames = []
        db.outputs.jointPositions = []

        try:
            data_item_id = str(db.inputs.dataItemId or "").strip()
            if not data_item_id:
                db.log_error("MTConnect Twin: no DataItem ID specified")
                return False

            extension = get_extension_instance()
            if extension is None:
                carb.log_warn("MTConnect Twin: MTConnect extension instance not available")
                return False

            # 1) Fetch the observation from the scene-scoped stream.
            observation = extension.mtconnect_client.get_observation(data_item_id)
            if not observation:
                carb.log_warn(f"MTConnect Twin: DataItem '{data_item_id}' not found in stream cache")
                db.outputs.execOut = db.inputs.execIn
                return True

            # 2) Parse the value into {joint_name: position}.
            mapping = parse_joint_mapping(observation.get("value"))
            if not mapping:
                db.outputs.execOut = db.inputs.execIn
                return True

            joint_names = list(mapping.keys())
            joint_positions = [mapping[n] for n in joint_names]
            db.outputs.jointNames = joint_names
            db.outputs.jointPositions = joint_positions

            # 3) Resolve + initialize the articulation (lazy, retries until ready).
            robot_path = OgnMTConnectTwin._resolve_robot_path(db)
            if not robot_path:
                db.log_error("MTConnect Twin: no Articulation Root selected (use the Select Target button)")
                return False

            art = state.ensure_articulation(robot_path)
            if art is None:
                # Not ready yet (physics not playing) -- pass exec through, retry next tick.
                db.outputs.execOut = db.inputs.execIn
                return True

            # 4) Map joint names -> DOF indices and apply via ArticulationController.
            indices = []
            positions = []
            for name, pos in zip(joint_names, joint_positions):
                idx = state.dof_index_by_name.get(name)
                if idx is None:
                    if name not in state.warned_missing_joints:
                        carb.log_warn(
                            f"MTConnect Twin: joint '{name}' from DataItem '{data_item_id}' "
                            f"is not a DOF of '{robot_path}'; skipping. "
                            f"Available: {list(state.dof_index_by_name.keys())}"
                        )
                        state.warned_missing_joints.add(name)
                    continue
                indices.append(idx)
                positions.append(pos)

            if indices:
                from isaacsim.core.utils.types import ArticulationAction

                action = ArticulationAction(
                    joint_positions=np.array(positions, dtype=np.float32),
                    joint_indices=np.array(indices, dtype=np.int32),
                )
                art.apply_action(action)

            db.outputs.execOut = db.inputs.execIn

        except Exception as e:
            db.log_error(f"MTConnect Twin compute error: {e}")
            carb.log_error(f"MTConnect Twin: {traceback.format_exc()}")
            return False

        return True
