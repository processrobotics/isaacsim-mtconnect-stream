# SPDX-FileCopyrightText: Copyright (c) 2022-2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Standalone Isaac Sim demo for the MTConnect Twin OmniGraph node.

Mirrors mtconnect_cube_demo.py, but instead of driving a cube it loads a USD
scene containing:
    - a device articulation (robot, CNC, etc.)
    - an action graph with:  On Playback Tick -> MTConnect Twin

The MTConnect Twin node fetches the configured DataItem from the scene-scoped
MTConnect stream, parses its value as {joint_name: position}, and drives the
articulation using the Isaac Sim ArticulationController framework.

Usage:
    isaacsim python mtconnect_twin_demo.py

The mtconnect_twin_demo.usd scene is expected to contain the MTConnect Twin
action graph already wired up. Build it once in the editor (On Playback
Tick.tick -> MTConnectTwin.execIn, set DataItem ID + Articulation Root) and
save next to this script. If the USD is missing, the script still launches so
you can author it.
"""

import os

from isaacsim import SimulationApp

this_dir = os.path.dirname(os.path.abspath(__file__))
usd_path = os.path.join(this_dir, "mtconnect_twin_demo.usd")

# Connection settings -- override for your own agent / device.
AGENT_ADDRESS = "demo.mtconnect.org/OKUMA"
# DataItem whose value is a {joint_name: position} mapping. This must match the
# "DataItem ID" property set on the MTConnect Twin node inside the USD scene.
JOINT_DATAITEM_ID = "MTConnectTwinJointPositions"

simulation_app = SimulationApp({"headless": False})

import carb
import omni.timeline
import omni.usd
from isaacsim.core.utils.extensions import enable_extension

exts = [
    "omni.graph.action",
    "omni.graph.core",
    "omni.graph.ui",
    "omni.graph.action_ui",
    "isaacsim.mtconnect.stream",
]
for ext in exts:
    if not enable_extension(ext):
        carb.log_error(f"Failed to enable extension: {ext}")

# Open the demo scene (graph + device) if present.
if os.path.exists(usd_path):
    carb.log_info(f"[MTConnect Twin Demo] Opening USD file: {usd_path}")
    omni.usd.get_context().open_stage(usd_path)
else:
    carb.log_warn(
        f"[MTConnect Twin Demo] {usd_path} not found. Launching an empty stage so you "
        f"can author the MTConnect Twin action graph (On Playback Tick -> MTConnect Twin)."
    )

# Let the stage settle.
for _ in range(100):
    simulation_app.update()
    stage = omni.usd.get_context().get_stage()
    if stage and len(list(stage.GetPseudoRoot().GetChildren())) > 0:
        break

# Connect the scene-scoped MTConnect stream the MTConnect Twin node reads from.
from isaacsim.mtconnect.stream.impl.extension import get_extension_instance

extension_instance = get_extension_instance()
extension_instance.reload_settings_from_usd()

carb.log_info(f"[MTConnect Twin Demo] Connecting to agent {AGENT_ADDRESS}...")
# Filter to just the joint DataItem to keep the stream lean (optional).
xpath = f"//DataItems/DataItem[@id='{JOINT_DATAITEM_ID}']"
if extension_instance.connect(AGENT_ADDRESS, xpath=xpath):
    carb.log_info("[MTConnect Twin Demo] Connected. Starting streaming...")
    extension_instance.start_streaming()
else:
    carb.log_error(
        "[MTConnect Twin Demo] Failed to connect. The MTConnect Twin node will idle "
        "(pass-through) until the stream provides the DataItem."
    )

# Play -- On Playback Tick begins firing the MTConnect Twin node each frame.
timeline = omni.timeline.get_timeline_interface()
timeline.play()

carb.log_info("[MTConnect Twin Demo] Running. Press Ctrl+C or close the window to exit.")
try:
    while simulation_app.is_running():
        simulation_app.update()
except KeyboardInterrupt:
    pass
finally:
    if extension_instance:
        extension_instance.stop_streaming()
        extension_instance.disconnect()
    simulation_app.close()
