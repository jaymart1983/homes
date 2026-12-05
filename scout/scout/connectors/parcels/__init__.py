"""Parcel connectors (work package PC-4, subsystem-property-context.md sections 5 and 7).

Four ArcGIS layers give the parcel values of a listing:
- slco_parcels: Salt Lake County Land/MapServer/1 (value, taxable value, tax rate).
- slc_parcels: Salt Lake City parcel layer (zoning and flags, values only as a fallback).
- ugrc_lir_utah: UGRC SGID Parcels_Utah_LIR (Lehi).
- ada_parcels: Ada County Parcels/FeatureServer/5.

Modules:
- query.py: query parameters, the response reader and the owner-field rules.
- layers.py: the layer list and the field maps to core.parcel.
- geometry.py: point-in-polygon and distance for the 5 m buffer step.
- source.py: the ParcelSource objects for the PC-2 matcher, and EgressParcelHttp.
- run.py: fetch_listing_parcel() matches and stores the parcel of one listing.

The provider rows (hosts, path prefixes, gap, daily budget) are in migration 0360_pc_4_parcel_providers.sql.
Each provider is disabled after install. No module of this package imports an HTTP library.
"""
