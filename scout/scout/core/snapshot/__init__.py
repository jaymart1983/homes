"""Map snapshots for /mcp results (work package OPT-SNAP, PLAN.md sections 7.5 and 13.9).

The package draws a small map image from the local PMTiles file of owner action 0.16.

Rules:
- The package sends no request. It reads one local file.
- The package takes no image input. It reads vector tiles only and refuses a raster archive.
  Thus a snapshot never holds a portal image.
- The part is optional. The setting optional.map_snapshots turns it on (scout.mcp.tools.map_snapshot).
"""
