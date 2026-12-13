# Changelog

## [1.1.0] - 2026-06-22
### Added
- "MTConnect Twin" OmniGraph node (`OgnMTConnectTwin`): fetches a configured
  DataItem from the scene-scoped MTConnect stream, parses its value as a
  `{joint_name: position}` mapping, and drives a selected device articulation
  root (robot, CNC, etc.) via the Isaac Sim ArticulationController framework.
  Replaces the MTConnect Stream Node + Python script node + Articulation
  Controller chain. Re-validates the articulation handle each tick so it
  survives timeline stop/restart cycles.
- `mtconnect_twin_demo.py` standalone example (mirrors `mtconnect_cube_demo.py`).

## [1.0.1] - 2025-01-21
### Changed
- Update extension description and add extension specific test settings


## [0.1.0] - 2026-01-28

### Added

- Initial version of isaacsim.mtconnect.stream Extension
