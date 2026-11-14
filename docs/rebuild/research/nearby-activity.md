# Activity near a listing: road work, development applications, plans and permits

Date of research: 2026-11-14.
Areas: Salt Lake City, the other cities of Salt Lake County, Lehi (Utah County), Boise, and the other cities of Ada County.
Purpose: an on-demand "activity near this listing" report with a radius of 0.25, 0.5 and 1 mile. The couple starts it from a button on a listing, or the app starts it when they mark a listing as a favorite.

## 1. Short answer

- **Most of the data exists as free ArcGIS REST layers with no key.** Each layer accepts a point and a radius in one query. I tested this on five services (section 9.2).
- **Road work:**
  - Utah: the UDOT project layer (all state road projects, updated daily) and the UDOT Traffic API (live closures and roadwork, free key).
  - Salt Lake City: a street-closure layer from Accela, "updated nightly".
  - Lehi: a road-closure layer and a road-encroachment-permit layer, both edited on 2026-11-02.
  - Ada County: ACHD is the road agency for all cities. Its "Roadwork in the Area" (RITA) layer has 456 current and 114 pending projects. Last edit 2026-11-13.
  - Idaho state roads: the Idaho 511 API (free key) and the ITD ITIP project layer.
- **Development applications:**
  - Boise: the Development Tracker layer (984 records, edited 2026-11-14). It has the record type, status and next hearing date.
  - All Ada County cities: the COMPASS "Entitlements" layer (1,066 records in Ada and Canyon counties, newest application 2026-11-02).
  - Salt Lake City: an "Active Planning Petitions" layer exists, but its newest application date is 2025-11-05. It is probably stale.
  - Draper: a "Developments" layer (edited 2026-10-23).
  - Lehi and the other Salt Lake County cities: no application layer found. Portal and agenda only.
- **Plans:** good coverage. WFRC gives the regional transportation plan, the TIP and a generalized future land-use map for Salt Lake County and Utah County. Each future land-use polygon has a link to the source general plan (often a PDF). ACHD gives its Five-Year Plan projects. Boise, Meridian, Ada County and Lehi publish future land-use or general-plan layers.
- **Building permits near a point:** still the weak part. See `local-records.md`. Only Salt Lake City (stale since 2025-04-03) and Boise (166 high-impact permits) have layers. Right-of-way permits (Lehi encroachments, SLC transportation permits, ACHD RITA permit numbers) are a partial substitute for "other houses getting worked on".
- **Recommendation:** live on-demand ArcGIS REST queries at the listing point with a 1-mile radius. The app sorts the results into the 0.25, 0.5 and 1 mile bands. The app stores the report. Cost: 0 USD. Requests for one report: 6 to 12 (section 10).
- **Fallback:** a weekly import of the same layers into PostGIS. The report then reads local tables. The import also gives map overlays.

## 2. Method and limits

- I read `local-records.md`, `design/subsystem-property-context.md`, `slc.md` and `boise-compare.md` first. I do not repeat their permit, parcel and transit facts.
- I sent read requests to public government ArcGIS services and to the ArcGIS Online search API. I read the UDOT and Idaho 511 developer pages.
- Requests for each host:
  - `maps.slc.gov`: 20.
  - `services1.arcgis.com`: 21, spread over three organizations (Boise, WFRC, Meridian). This is one request more than the limit of the task. I report it here.
  - `gis.achdidaho.org`: 18. `swidrdc.org` (COMPASS): 9. `services5.arcgis.com` (Lehi): 9. `www.arcgis.com` (search): 8. `services.arcgis.com` (UDOT): 4. Other hosts: 3 or fewer.
- I did not request a UDOT or Idaho 511 developer key. I did not call those APIs. Their fields come from the documentation pages.
- I did not send a request to any real-estate portal.
- I did not read the terms of use of the UDOT Traffic API or Idaho 511.
- "Last edit" dates come from the `editingInfo` of each layer, or from the newest date value in the data. MapServer layers often have no `editingInfo`. Then I say "not shown".

## 3. Question 1: road construction sources

| Source | Area | Access | Format | Main fields | Currency |
|---|---|---|---|---|---|
| UDOT Projects (`Projects_as_Lines`, ePM data) | All Utah state projects. Also local projects with UDOT funds. | ArcGIS REST hosted FeatureServer. No token. Max 2,000 records each page. | JSON, GeoJSON (Esri hosted) | `pin`, `pin_desc`, `public_desc`, `pin_stat_nm` (for example "Under Construction", "Advertised", "STIP", "Scoping"), `proj_typ_nm`, `forecast_st_yr`, `projected_start_date`, `est_compl_dat`, `substantially_complete_date`, `project_value`, `cnty_name`, `route_id`, line geometry. Also contact name, phone, e-mail fields (do not store). | `dataLastEditDate` 2026-11-14 |
| UDOT Traffic API, `/api/v2/get/event` | All Utah roads in the UDOT Traffic system | REST. Free developer key. "Ten calls every 60 seconds." | JSON or XML | `ID`, `Organization`, `RoadwayName`, `Description`, `StartDate`, `PlannedEndDate`, `LastUpdated`, `Latitude`, `Longitude`, `LatitudeSecondary`, `LongitudeSecondary`, `EventType` (`roadwork`, `closures`, `accidentsAndIncidents`), `EventCategory`, `IsFullClosure`, `LanesAffected`, `EncodedPolyline`, `DetourInstructions`, `County` | Live |
| UDOT old ePM MapServer (`maps.udot.utah.gov/central/.../EPM_All_Projects_as_Lines`) | Same data | Now returns "Token Required" (HTTP 200 with error 499) | — | — | Do not use |
| Salt Lake City, `transportation/accela_Transportation/MapServer` | Salt Lake City streets | ArcGIS REST MapServer. No token. | JSON | Layers: `currentPermits` (0), `DOT Permit Starts Today` (1), `Future Permits` (2), `DOT Street Closures` (6), `DOT Future Street Closures` (7). Closure fields: `PermitNumber`, `closureType`, `fullClosure`, `USER_StartDate`, `USER_EndDate`, `USER_GenWorkType`, `USER_SpecWorkType`, `USER_Description`, `USER_OnStreet`, `USER_CityProjectNum`, line geometry. Also applicant and business name, phone and e-mail (do not store). | Service description: "Transportation permits from accela updated nightly". Count not measured. |
| Salt Lake City, `RoadClosures/Active_Road_Closures/MapServer/1` | Salt Lake City | ArcGIS REST | JSON | Not examined | Not measured |
| Salt Lake City, `Accela/Accela_Permits_v2/MapServer/0` "Active Engineering Permits" and `/2` "Active Transportation Permits" | Salt Lake City | ArcGIS REST | JSON | Not examined. Layer 1 of the same service (building permits) stopped on 2025-04-03 (`local-records.md`). | Not measured. Probably stale like layer 1. |
| Salt Lake City Engineering "Roadway Projects and Public Way Permits" map and the reconstruction map | Salt Lake City | Web map pages | Portal only | — | The city says that not all projects are on the map |
| Salt Lake County Public Works / Greater Salt Lake MSD | Unincorporated county and metro townships | HTML page "Construction Projects". No layer found. | Portal only | — | — |
| South Salt Lake "Construction Projects Map" | South Salt Lake | Web map. Layer not examined. | Portal only (not verified) | — | — |
| South Jordan `Planning/CapitalProjects_public/MapServer` | South Jordan | ArcGIS REST. Layers 0 and 1 (current), 2 and 3 (completed). | JSON | `Project_Name`, `Project_Phase`, `Project_Status`, `Project_Description`, `Location`, `Milestones`, `URL` | Not shown |
| Millcreek `CityCapitalImprovementProjects/FeatureServer/0` | Millcreek | ArcGIS REST hosted | JSON | `ProjectName`, `ProjectType`, `Status`, `StartDate`, `EndDate`, `Budget`, `Webpage` | Last edit 2026-08-28 |
| Lehi `Road_Closures_view/FeatureServer/1` | Lehi | ArcGIS REST hosted. No token. | JSON | `ProjectOverview`, `Contractor`, `WorkArea`, `Description`, `Reason`, `RoadName`, `BeginDate`, `EndDate`, line geometry | Last edit 2026-11-02 |
| Lehi `Road_Encroachment_Permits_WFL1_view/FeatureServer/0` | Lehi | ArcGIS REST hosted | JSON | Same fields as the closures, point geometry. 267 records. Newest `BeginDate` 2026-11-02. | Last edit 2026-11-02 |
| UDOT project pages (`udotinput.utah.gov`) | Large projects, for example 2100 North in Lehi | Web pages | Portal only | — | Link from the UDOT `pin` |
| Idaho 511 API, `/api/v2/get/event` | All Idaho roads in the 511 system | REST. Free developer key. "Ten calls every 60 seconds." | JSON or XML | Same schema as UDOT, plus `Cause` and `FunctionalClass`. `EventType`: `roadwork`, `closures`, `accidentsAndIncidents`. | Live |
| Idaho 511 WZDx feed (`/api/wzdx`) | Idaho work zones | Work Zone Data Exchange format | GeoJSON (WZDx standard) | Not examined | Live (not verified) |
| ITD `GDWarehouse/Capital_Projects/FeatureServer` | Idaho state highway program | ArcGIS REST. No token. Layers 3 to 6: `ITIP_Lines_State`, `ITIP_Lines_Regional`, `ITIP_Points_State`, `ITIP_Points_Regional`. Layers 0 to 2: OTIS points, lines, labels. | JSON, GeoJSON, PBF | `KeyNo`, `ProgramYear`, `Program`, `Location`, `Route`, `City`, `County`, `PublicDescription`, `Category`, `MajorProgram`, cost for each phase and year (`P2027_CN` to `P2032_RW`) | Not shown. Fields cover program years 2027 to 2032. |
| ACHD `RITA/RITA_Public/FeatureServer/0` "RITA Projects" | All public roads of Ada County (ACHD and permitted non-ACHD work) | ArcGIS REST. No token. | JSON | `PROJECT_STATUS` ("Current Projects", "Pending Projects"), `ROADWAY`, `LOCATION`, `START`, `FINISH`, `CITY`, `PURPOSE`, `TYPE`, `CONTRACTOR`, `PERMITNO`, `PROJ_NO`, `Department`, line geometry | 456 current, 114 pending. Newest `last_edited_date` 2026-11-13. Newest `START` 2027-01-30. |
| ACHD `RITA_Public/FeatureServer/1` "RITA WorkZones" | Ada County | Same | JSON | `Name`, `Comments`, `Start`, `Finish`, `Contractor`, `PermitNo`, polygon | Not measured |
| ACHD `ArcGIS_Hub/FYP_Road_Projects/FeatureServer/1`, also `FYP_Intersections`, `FYP_Sidewalk_Projects` | Ada County. Five-Year Plan (IFYWP). | ArcGIS REST. No token. | JSON | `ProjectName`, `PrjDesc`, `DesignYear`, `ROWYear`, `CNYear` (construction year), `MapCategory`, `Program`, `ProjectCost`, `ProjectID`. Also `PrjMgr` (staff name). | 991 road project lines. `last_edited_date` 2026-10-21. ACHD adopts a new plan each year (2026-2030 plan adopted 2025-10-22). |

Notes:

- UDOT project lines are segments. A 1-mile query near downtown Salt Lake City returned 765 segments but only 7 distinct projects (`returnDistinctValues` on `pin`). Some projects are statewide programs, for example "TSP/ Preemption Equipment for Transit Vehicles". The app must filter them.
- I did not find a Salt Lake County public works project layer.

Sources:

- https://www.udottraffic.utah.gov/developers/doc
- https://www.udottraffic.utah.gov/help/endpoint/event
- https://services.arcgis.com/pA2nEVnB6tquxgOW/arcgis/rest/services/Projects_as_Lines/FeatureServer/0
- https://data-uplan.opendata.arcgis.com/ (UPlan hub. The search API lists "Projects as Lines", "Projects as Points" and "All Projects".)
- https://maps.udot.utah.gov/central/rest/services/EPM/EPM_All_Projects_as_Lines/MapServer (token required)
- https://maps.slc.gov/server/rest/services/transportation/accela_Transportation/MapServer
- https://maps.slc.gov/server/rest/services/RoadClosures
- https://www.slc.gov/district4/bulletin-board/roadway-projects-and-public-way-permits-map/
- https://www.msd.utah.gov/399/Construction-Projects
- https://sslc.gov/490/Construction-Projects-Map
- https://gis2.southjordanutah.gov/server/rest/services/Planning/CapitalProjects_public/MapServer
- https://services9.arcgis.com/XRrSFvEwSsReIxuA/arcgis/rest/services/CityCapitalImprovementProjects/FeatureServer/0
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Road_Closures_view/FeatureServer/1
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Road_Encroachment_Permits_WFL1_view/FeatureServer/0
- https://udotinput.utah.gov/2100north
- https://511.idaho.gov/help/endpoint/event
- https://511.idaho.gov/developers/doc
- https://gisp.itd.idaho.gov/server/rest/services/GDWarehouse/Capital_Projects/FeatureServer
- https://gis.achdidaho.org/server/rest/services/RITA/RITA_Public/FeatureServer
- https://gis.achdidaho.org/server/rest/services/ArcGIS_Hub/FYP_Road_Projects/FeatureServer/1
- https://www.achdidaho.org/projects/achd-plans/five-year-plan

## 4. Question 2: development applications and land-use cases

| Source | Area | Access | Main fields | Size and currency |
|---|---|---|---|---|
| Salt Lake City `Accela/Accela_Permits_v2/MapServer/3` "Active Planning Petitions" | Salt Lake City | ArcGIS REST MapServer. No token. No pagination (`resultRecordCount` gives an error on some layers of this server). | `freshFromSQL_PermitNum` (for example `PLNPCM2019-00567`), `ApplicationSubType`, `WorkType`, `ProjectName`, `Description`, `AppliedDate`, `ApplicationStatus`, `Location`, `parcelNumber`, `link` (to Accela Citizen Access). The joined parcel fields include zoning and overlays. Also owner, applicant name, phone and e-mail (do not store). | 79 records. `AppliedDate` 1986-05-22 to 2025-11-05. **Probably stale.** No application in the last 12 months. |
| Salt Lake City Planning "Online Open Houses" | Salt Lake City | HTML list with petition numbers and addresses | Petition number, title, address | Current. No API. |
| Salt Lake City Planning "Public Meetings" | Salt Lake City | Agendas, minutes, decisions | PDF and HTML | Current |
| Salt Lake City `Hosted/Rezoned_Parcels`, `Hosted/Development_Agreement` | Salt Lake City | ArcGIS REST | Not examined | Not measured |
| Draper `DC_Developments/FeatureServer/6` "Developments" | Draper | ArcGIS REST hosted | `NAME`, `ADDRESS`, `YEAR`, `RECORDED_APPROVED_DATE`, `TYPE`, `CLASS`, `UNITS`, `NEW_UNITS`, `SF_DWELLING_UNITS`, `MF_DWELLING_UNITS`, `STATUS`, `ACRES`, `DENSITY`, `DEVELOPMENT_INFO`. The city says that a plat or site plan is attached to each feature. | Last edit 2026-10-23. Approved and recorded developments, not open applications. |
| Cottonwood Heights "Development Activity Report" | Cottonwood Heights | Web maps. One feature service is "March 2023". | Not examined | Probably old |
| West Valley City, West Jordan, Sandy, South Jordan, Herriman, Millcreek, Murray, Taylorsville, Riverton, Midvale, Holladay, South Salt Lake | Salt Lake County | City planning pages, agendas and permit portals. No public application layer found. | — | — |
| Greater Salt Lake MSD (unincorporated county, metro townships) | Salt Lake County | Agendas and portal. No layer found. | — | — |
| GatherGov "development pipeline" pages for Draper, Millcreek, Sandy, Herriman | Salt Lake County | Third-party. Full data appears to need a subscription. | — | Do not use |
| Lehi `Lehi_Subdivisions/FeatureServer/0` | Lehi | ArcGIS REST hosted | `Name`, `Acres`, `Effective_`, `Type` | Last edit 2026-04-16. Recorded subdivisions, not applications. |
| Lehi Planning Commission and City Council agendas | Lehi | Agendas | PDF and HTML | No application layer found |
| Boise `Development_Tracker_Open_Data/FeatureServer/0` | Boise | ArcGIS REST hosted. No token. | `RecordID`, `ParentRecordID`, `RecordName`, `RecordType`, `Status`, `AddToTrackerDate`, `PropertyAddress`, `ReviewAuthority`, `HearingBody`, `NextHearingDate`, `ZoningCode`, `Description`, `Website`, `ComprehensivePlanningArea`, `NeighborhoodAssociationName`, polygon | 984 records. Last edit 2026-11-14. Types: Project 506, Design Review-Historic 146, Zoning Certificate 99, Floodplain-Hillside 79, Subdivision 43, Record of Survey 36, Variance 26, Conditional Use 26, Annexation-Rezone 10, Comprehensive Plan Amendment 4. Status "Applications in Review" 262, "Awaiting Applications" 338. |
| Boise `PDS_Planning_Permits/FeatureServer/160` "PDS Permitting History" | Boise | ArcGIS REST hosted | `CaseNumber`, `CaseYear`, polygon | Last edit 2026-11-01. Case number only. |
| COMPASS `PreliminaryPlats/FeatureServer/0` "Entitlements_Regional" | Ada and Canyon counties, all cities | ArcGIS Server FeatureServer. No token. | `dev_name`, `agency`, `appdate`, `type`, `status`, `resunits_total`, `sfunits`, `mfunits`, `thunits`, `sfpermitted`, `mfpermitted`, `totalunitsremain`, `commsqft`, `landusetype`, `comments`, polygon | 1,066 records. Ada County: Boise 219, Meridian 176, Kuna 93, Eagle 78, Star 69, Ada County 41, Garden City 37. Newest `appdate`: Meridian 2026-11-02, Kuna 2026-10-20, Boise 2026-10-02. Edit date not shown. |
| Meridian | Meridian | Accela Citizen Access (`local-records.md`). Meridian ArcGIS Online has only footprints, pathways and future land use. | — | Use COMPASS for location |
| Eagle, Star, Kuna, Garden City, unincorporated Ada County | Ada County | Agendas and portals. Use COMPASS for location. | — | — |

Sources:

- https://maps.slc.gov/server/rest/services/Accela/Accela_Permits_v2/MapServer/3
- https://www.slc.gov/planning/open-houses
- https://www.slc.gov/planning/public-meetings/
- https://maps.slc.gov/server/rest/services/Hosted (service list)
- https://services2.arcgis.com/nAPVXppTJAHM40Se/ArcGIS/rest/services/DC_Developments/FeatureServer/layers
- https://services2.arcgis.com/3v8WCLenemzHlYhU/arcgis/rest/services/March_2023_Development_Activity_Report/FeatureServer
- https://www.westjordan.utah.gov/community-development/development-application-and-permits
- https://gis.sandy.utah.gov/WebApplications/GISmaps.html
- https://www.gathergov.com/municipalities/draper-ut/development-pipeline
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_Subdivisions/FeatureServer/0
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/Development_Tracker_Open_Data/FeatureServer/0
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/PDS_Planning_Permits/FeatureServer/160
- https://swidrdc.org/arcgis/rest/services/COMPASSData/PreliminaryPlats/FeatureServer/0
- https://services1.arcgis.com/AutSHdEbRDZToajo/arcgis/rest/services (Meridian service list)

## 5. Question 3: adopted and proposed plans

| Source | Area | Format | Main fields | Update frequency and last date |
|---|---|---|---|---|
| WFRC `2023_2050_RTP_Roadway_Projects_lines` (also `_points`), `2023_2050_RTP_Active_Transportation_Projects_*`, `2023_2050_RTP_Transit_Projects_points`, `2023_RTP_Transit_Projects_lines` | Wasatch Front region (Salt Lake, Davis, Weber, part of Box Elder). Includes UTA projects. | ArcGIS REST hosted | `name`, `description`, `jurisdiction`, `route_name`, `mode`, `improvement_type`, `phase` (plan phase), `cost`, `current_lanes`, `future_lanes`, `begin_place`, `end_place`, `factsheet` | Plan update every 4 years. Roadway lines data edit 2026-01-29. WFRC also has 2027 RTP work layers (`*_RTP27_gdb`). Not examined. |
| WFRC `TIP_2026_2031_gdb` (points and lines) and `TIP_2027_2032` | WFRC region | ArcGIS REST hosted | `pin`, `pin_desc`, `public_desc`, `proj_typ_nm`, `pin_stat_nm`, `forecast_st_yr`, `project_value`, `cnty_name` | Yearly TIP. 2026-2031 data edit 2025-07-08. 2027-2032 not examined. |
| WFRC `Generalized_Future_Land_Use_(MAG_and_WFRC_2025)` | Salt Lake County and Utah County, including Lehi | ArcGIS REST hosted | `CityLUType`, `City`, `County`, `GenLUType`, `MaxDUA`, `PlanSource` (link to the city general plan), `AnnexArea` | Data edit 2025-09-17. Lehi polygons link to the Lehi 2022 General Plan PDF. |
| WFRC `MAG_Roadway_lines_gdb`, `MAG_Transit_lines_gdb` | Mountainland (Utah County, includes Lehi) | ArcGIS REST hosted | Same schema as the WFRC RTP | Data edit 2021-03-09. **Old.** The current MAG plan layer was not found. |
| WFRC `Major_Regional_Development_Projects` | Wasatch Front | ArcGIS REST hosted | `Name` only | Data edit 2024-07-12 |
| UDOT Projects layer (section 3), status "Scoping", "STIP", "Funding", "Proposed" | Utah | ArcGIS REST | See section 3 | Daily |
| UTA GTFS and map services | UTA area | See `slc.md` section 8 | Current service only | — |
| Salt Lake City `Planning/Small_Area_Plan_Boundaries__February_2024`, `Planning/Sugar_House_Master_Plan`, the Northwest plan services, `Hosted/Master_Plan_Areas`, `Hosted/Future_Land_Use_Source_Reference`, `Hosted/CIP_Projects_2020_2022_*`, `Hosted/dot_cip_source_v2` | Salt Lake City | ArcGIS REST | `dot_cip_source_v2`: `name`, `department`, `year`, `budget`, `allocated_`, `funded`, `type`. Others not examined. | CIP sample record year 2022. **Currency not measured.** The CIP layer names say 2020 to 2022. |
| Millcreek CIP, South Jordan capital projects | Two cities | ArcGIS REST | See section 3 | See section 3 |
| Lehi `Lehi_General_Plan`, `Lehi_General_Plan_Overlays` | Lehi | ArcGIS REST hosted | `Code`, `Descriptio`, `Acres`, `Link` | Last edit 2026-04-16 |
| Lehi Active Transportation Plan (`Lehi_BikePed_Plan`, UPlan), `Master_Planned_Bike_Facilities` | Lehi | ArcGIS REST hosted | Not examined | Item modified 2026-08-19 and 2026-10-14 |
| ACHD Five-Year Plan layers (section 3) | Ada County | ArcGIS REST | See section 3 | Yearly. Edit 2026-10-21. |
| ACHD `Trakit/TRAKiT_Data/MapServer`: `Planning_CIP_Roadways2020` (11), `Planning_CIP_Intersections2020` (10), `Planning_CorridorStudies` (12), `Maint_RdMoratorium` (15) | Ada County | ArcGIS REST MapServer | Not examined | The CIP layer names say 2020 |
| ACHD Integrated Five-Year Work Plan document | Ada County | PDF | Project lists | Yearly |
| COMPASS `TIP_Reporting_Updated/MapServer` (TIP Roads 3, Intersections 0, Areas 2) | Ada and Canyon counties | ArcGIS REST MapServer | `project_name`, `project_description`, `key_number`, `tip_years`, `project_construction_year`, `total_cost`, `status`, `project_type` | Not shown |
| COMPASS `TransportationPlanning/MapServer/0` "TreasureValley_PEL_Study_Alignments", `ACHD_Future_Year_Projects`, BRT guideway layers (`Fairview_Franklin_BRT_Exclusive_Transit_Guideway`, `Highway_I80_I184_BRT_BAT_Transit_Guideway`) | Treasure Valley | ArcGIS REST | Not examined | `ACHD_Future_Year_Projects` item modified 2026-04-09 |
| COMPASS `CommonFeatures/FeatureServer/13` "Regional Comprehensive Plans", `/14` "Current Land Use" | Ada and Canyon counties | ArcGIS REST | Not examined | Item modified 2026-10-19 |
| COMPASS Communities in Motion 2050 (long-range plan) | Treasure Valley | Plan document | — | No project layer found |
| Boise `FutureLandUse/FeatureServer/0` | Boise | ArcGIS REST hosted | `LandUse`, `Acres` | Last edit 2026-11-08 |
| Boise `ComprehensivePlanningAreas`, `Annexations`, `DevelopmentAgreements`, `PDS_Infill_Incentive`, `Zoning_Code_Rewrite_Conversion_Map` | Boise | ArcGIS REST hosted | Not examined | Items modified in November 2026 |
| Ada County `Ada_County_Future_Land_Use`, `Meridian_Future_Land_Use`, `Eagle_Future_Land_Use`, `Star_Future_Land_Use`, `Garden_City_Future_Land_Use`, `Boise_Future_Land_Use` | Ada County | ArcGIS REST hosted (Ada County organization) | Not examined | Items modified 2026-11-09 |
| Meridian `Meridian_Future_Land_Use` (city organization) | Meridian | ArcGIS REST hosted | Not examined | Item modified 2026-11-13 |
| Valley Regional Transit "ValleyConnect 2.0" plan | Ada and Canyon counties | PDF (not verified). Current service is in the VRT GTFS (`boise-compare.md` 5.4). | — | — |

Sources:

- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services (WFRC service list)
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/2023_2050_RTP_Roadway_Projects_lines/FeatureServer/0
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/TIP_2026_2031_gdb/FeatureServer
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/Generalized_Future_Land_Use_(MAG_and_WFRC_2025)/FeatureServer/0
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/MAG_Roadway_lines_gdb/FeatureServer/0
- https://maps.slc.gov/server/rest/services/Planning
- https://maps.slc.gov/server/rest/services/Hosted/dot_cip_source_v2/FeatureServer/0
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_General_Plan/FeatureServer/0
- https://services.arcgis.com/pA2nEVnB6tquxgOW/arcgis/rest/services/Lehi_BikePed_Plan/FeatureServer
- https://gis.achdidaho.org/server/rest/services/Trakit/TRAKiT_Data/MapServer
- https://achdidaho.org/projects/achd-plans/integrated-five-year-work-plan
- https://swidrdc.org/arcgis/rest/services/COMPASSData/TIP_Reporting_Updated/MapServer
- https://swidrdc.org/arcgis/rest/services/COMPASSData/CommonFeatures/FeatureServer
- https://services6.arcgis.com/2S9FP4vfcUQQ8G1T/arcgis/rest/services (COMPASS ArcGIS Online services)
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/FutureLandUse/FeatureServer/0
- https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services (Ada County service list)
- https://services1.arcgis.com/AutSHdEbRDZToajo/arcgis/rest/services/Meridian_Future_Land_Use/FeatureServer

## 6. Question 4: building permits near a point

The permit sources are in `local-records.md` section 6. This table adds the query method only.

| Source | Point and radius | Box | Parcel | Note |
|---|---|---|---|---|
| Salt Lake City `Accela_Permits_v2/MapServer/1` (active building permits) | Yes (ArcGIS `geometry` + `distance`). Not tested on this server in this run. | Yes | Yes (`ParcelNumber`) | Stale since 2025-04-03 |
| Salt Lake City `accela_Transportation` permits (layers 0 to 2) | Yes (not tested) | Yes | No (address) | Right-of-way work, "updated nightly". Shows street work near a house, not work inside a house. |
| Boise `PDS_BuildingPermits_HighImpact` | Yes (hosted layer) | Yes | Yes | 166 permits, mostly commercial |
| Boise PDS Online reports | No | No | No | PDF or Excel for a date range. Download only. |
| Lehi `Road_Encroachment_Permits` | Yes (hosted layer) | Yes | No | Right-of-way permits. 267 records. |
| ACHD RITA | Yes (tested) | Yes | No | `PERMITNO` on permitted work in the road |
| COMPASS Entitlements | Yes (tested) | Yes | No | `sfpermitted`, `mfpermitted` give permitted unit counts for each development, not single permits |
| Shovels free plan | Not verified | Not verified | Address | `local-records.md` section 7. Test gate T2 in the property-context design. |
| All other city portals | No | No | Search by address or permit number in the portal | Link only |

Result: for "other houses getting worked on", no source gives single-house building permits near a listing outside the stale Salt Lake City layer. The app can show right-of-way permits (Salt Lake City, Lehi, Ada County) and new developments (Boise tracker, COMPASS, Draper) instead.

## 7. Question 5: query method and service type for each source

ArcGIS REST query parameters for a point and a radius: `geometry=<lon>,<lat>`, `geometryType=esriGeometryPoint`, `inSR=4326`, `distance=1`, `units=esriSRUnit_StatuteMile`, `spatialRel=esriSpatialRelIntersects`. A box uses `geometryType=esriGeometryEnvelope`. A parcel query uses the parcel polygon as `geometry`, or a `where` clause on a parcel field.

| Source | Service type | Point + radius | Box | Parcel |
|---|---|---|---|---|
| UDOT Projects | ArcGIS REST (hosted FeatureServer) | Yes (tested) | Yes | No |
| UDOT Traffic API events | Custom REST (JSON/XML), key | No. Returns all events. The app filters by distance. | No (local filter) | No |
| Idaho 511 events | Custom REST (JSON/XML), key. Also WZDx. | No. Local filter. | No (local filter) | No |
| ITD ITIP | ArcGIS REST (FeatureServer) | Yes | Yes | No |
| SLC closures, permits, petitions | ArcGIS REST (MapServer, ArcGIS Server) | Yes (standard parameter; not tested on this server) | Yes | Petitions and building permits: yes (`parcelNumber`) |
| SLC plans and CIP | ArcGIS REST (FeatureServer and MapServer) | Yes | Yes | No |
| South Jordan capital projects | ArcGIS REST (MapServer) | Yes | Yes | No |
| Millcreek CIP, Draper developments | ArcGIS REST (hosted) | Yes | Yes | No |
| Lehi closures, encroachments, general plan, subdivisions | ArcGIS REST (hosted) | Yes (tested on closures) | Yes | No |
| WFRC RTP, TIP, future land use | ArcGIS REST (hosted) | Yes | Yes | No |
| ACHD RITA and Five-Year Plan | ArcGIS REST (ArcGIS Server FeatureServer) | Yes (tested on RITA) | Yes | No |
| COMPASS entitlements, TIP | ArcGIS REST (FeatureServer, MapServer) | Yes (tested on entitlements) | Yes | No |
| Boise Development Tracker, future land use | ArcGIS REST (hosted) | Yes (tested on tracker) | Yes | `PropertyAddress` only |
| Ada County and Meridian future land use | ArcGIS REST (hosted) | Yes | Yes | No |
| Agendas, general plan documents, ACHD IFYWP, ValleyConnect 2.0 | PDF only | No | No | No |
| City permit portals, SLC Open Houses, MSD construction page | Portal only (HTML) | No | No | Search by address |

I found no Socrata, CKAN or WFS source for these topics in the five areas.

## 8. Question 6: how current is each source

| Source | Last date that I can see | Judgment |
|---|---|---|
| UDOT Projects | Data edit 2026-11-14 | Current (daily) |
| UDOT Traffic API, Idaho 511 | Live feeds (documentation) | Current |
| SLC transportation closures | "updated nightly" (service text). Count not measured. | Probably current |
| SLC Active Planning Petitions | Newest `AppliedDate` 2025-11-05 | Probably stale |
| SLC active building permits | Newest `OpenedDate` 2025-04-03 (`local-records.md`) | Stale |
| SLC CIP layers | Sample `year` 2022 | Probably old. Not measured. |
| Lehi closures and encroachments | 2026-11-02 | Current |
| Lehi general plan and subdivisions | 2026-04-16 | Updated in 2026 |
| Millcreek CIP | 2026-08-28 | Updated in 2026 |
| Draper developments | 2026-10-23 | Current |
| South Jordan capital projects | Not shown | Not known |
| WFRC RTP roadway | Data 2026-01-29 | Plan cycle (4 years) |
| WFRC TIP 2026-2031 | Data 2025-07-08 | Yearly |
| WFRC future land use 2025 | Data 2025-09-17 | Update cycle not stated |
| MAG roadway layer (Lehi) | 2021-03-09 | Old |
| ITD ITIP | Not shown. Fields cover 2027 to 2032. | Yearly program |
| ACHD RITA | 2026-11-13 | Current |
| ACHD Five-Year Plan | 2026-10-21 | Yearly |
| COMPASS entitlements | Newest `appdate` 2026-11-02 | Current |
| COMPASS TIP | Not shown | Not known |
| Boise Development Tracker | 2026-11-14 | Current |
| Boise future land use | 2026-11-08 | Current |
| Ada County and Meridian future land use | Item modified 2026-11-09 and 2026-11-13 | Current |

## 9. Question 7: PDF and agenda sources, and two tests

### 9.1 PDF-only or agenda-only sources

| Source | Area | Link | Location in the document |
|---|---|---|---|
| Planning commission and city council agendas | All cities | Each city meeting page (SLC: https://www.slc.gov/planning/public-meetings/) | Address or parcel number in the text |
| City general plans | Each city | WFRC future land-use `PlanSource` field gives the link for each polygon | Maps as images |
| SLC monthly building permit reports | Salt Lake City | https://www.slcdocs.com/building/ (example in `local-records.md`) | Address in a table |
| Boise PDS reports | Boise | https://pdsonline.cityofboise.org/pdsonline/Monthly.aspx | Address in a table (PDF or Excel) |
| ACHD Integrated Five-Year Work Plan | Ada County | https://achdidaho.org/projects/achd-plans/integrated-five-year-work-plan | Not needed. The FYP layers have the same projects. |
| ValleyConnect 2.0, Communities in Motion 2050 | Treasure Valley | VRT and COMPASS sites | Corridor names |

Can the app link to them? Yes. The report can show one link for each city: "Agendas for <city>". The future land-use polygon gives the plan link at the listing point.

Can the app extract a location? Possible, but I do not recommend it:

- The app would download each PDF, read the text, find addresses and parcel numbers, and geocode them with the UGRC or Ada County address points.
- Agenda formats differ for each city and change without notice. Estimate: low accuracy and a high maintenance cost for two users.
- An agenda download is a scrape of a city web site from the home IP address. The volume is small, but the rule of this project is to avoid scrapers.
- Exception: the Boise PDS Excel report has a table format. A monthly download is simple. It adds Boise permits only.

### 9.2 Test: point and 1-mile radius (2026-11-14)

| Service | Test point | Filter | Result |
|---|---|---|---|
| Boise Development Tracker | 43.570, -116.170 (southeast Boise) | none | 324 records at 1 mile. 15 at 0.25 mile. Several records share one polygon (parent and child records). |
| ACHD RITA Projects | same | none | 10 |
| COMPASS Entitlements | same | none | 0 |
| UDOT Projects | 40.723, -111.865 (Salt Lake City, 1300 East area) | active statuses | 765 segments, 7 distinct projects |
| Lehi Road Closures | 40.391, -111.851 (Lehi) | none | 43 (includes ended closures. Filter on `EndDate`.) |

Result: the radius query works on all five. The app must remove duplicates (UDOT `pin`, Boise `ParentRecordID`) and old records (end date in the past).

## 10. Question 8: coverage table

Legend: API = machine query with location. Download = file. Portal only = search page or map for a person. PDF only = documents. None = not found.

| Source type | Salt Lake City | Other Salt Lake County cities | Lehi | Boise | Other Ada County cities |
|---|---|---|---|---|---|
| State road projects | API (UDOT Projects) | API (UDOT Projects) | API (UDOT Projects) | API (ITD ITIP) | API (ITD ITIP) |
| Live closures and roadwork, state system | API (UDOT Traffic, key) | API (UDOT Traffic, key) | API (UDOT Traffic, key) | API (Idaho 511, key) | API (Idaho 511, key) |
| Local road work and closures | API (SLC transportation closures) | Portal only. API in South Jordan and Millcreek (capital projects). | API (Lehi closures and encroachments) | API (ACHD RITA) | API (ACHD RITA) |
| Local road capital plans | API (SLC CIP, probably old) | Portal only or PDF only. API in South Jordan and Millcreek. | PDF only (not found as a layer) | API (ACHD Five-Year Plan) | API (ACHD Five-Year Plan) |
| Regional transportation plan and TIP | API (WFRC RTP, TIP) | API (WFRC RTP, TIP) | API (MAG layer from 2021, old). UDOT Projects covers state roads. | API (COMPASS TIP). Long-range plan: PDF only. | API (COMPASS TIP). Long-range plan: PDF only. |
| Transit projects | API (WFRC RTP transit) | API (WFRC RTP transit) | API (MAG transit layer, 2021, old) | API (COMPASS BRT guideway layers, not examined). VRT plan: PDF only. | Same as Boise |
| Development applications | API (SLC petitions, probably stale). Portal only for current cases. | Portal only. API in Draper (approved developments). | Portal only (agendas). Recorded subdivisions: API. | API (Boise Development Tracker, COMPASS) | API (COMPASS entitlements) |
| Future land use and general plan | API (WFRC FLU, SLC plan layers) | API (WFRC FLU, link to PDF plan) | API (Lehi general plan, WFRC FLU) | API (Boise FLU) | API (Ada County FLU for each city) |
| Building permits | API (partial, stale) | Portal only | Portal only | API (high-impact only). Download (PDF or Excel reports). | Portal only |
| Right-of-way permits | API (SLC transportation permits) | None found | API (Lehi encroachments) | API (ACHD RITA `PERMITNO`) | API (ACHD RITA `PERMITNO`) |
| Agendas | PDF only | PDF only | PDF only | PDF only (the tracker has hearing dates) | PDF only |

## 11. Question 9: recommendation for the on-demand report

### 11.1 Options

| Option | What | Cost | Requests for each report | Fit |
|---|---|---|---|---|
| A. Live ArcGIS REST queries on demand | One point + 1-mile query to each layer for the area. The app computes the distance in PostGIS and puts each result in the 0.25, 0.5 or 1 mile band. The app stores the report with `fetched_at`. | 0 USD | 5 to 12 (11.3) | **Strong** |
| B. Weekly import into PostGIS | A worker job imports each layer, clipped to the areas of interest. The report reads only local tables. | 0 USD | 0 at report time. Weekly import: estimate 40 to 80 requests. | Possible (fallback). It also gives map overlays. |
| C. Option A plus PDF agenda extraction | Option A, plus text extraction from agendas | 0 USD | Many | Weak. Fragile. It is a scrape. |
| D. Commercial permit and project data (Shovels, ATTOM, BuildZoom) | See `local-records.md` | 0 to 2,250 USD | — | Not viable for this topic. Shovels free plan only for the permit test. |

### 11.2 Recommendation (Option A)

1. The listing panel gets a button "Activity nearby". The favorite action starts the same job.
2. The job selects the source list from the area of the listing (Salt Lake City, other Salt Lake County city, Lehi, Boise, other Ada County city).
3. The job sends one query to each layer with `distance=1`, `units=esriSRUnit_StatuteMile`, and a fixed `outFields` list. The list never contains owner, applicant, contact, phone or e-mail fields.
4. For the UDOT Traffic API and Idaho 511, the job reads the cached statewide event list. The cache lives 15 minutes. The job filters by distance locally.
5. The job removes duplicates (UDOT `pin`, Boise `ParentRecordID`), ended items (end date in the past) and statewide UDOT programs.
6. The job stores each item with: source, item id, type (road work, closure, application, plan, permit), title, status, start and end dates, distance band, link, `fetched_at`.
7. The report shows three groups (0.25, 0.5, 1 mile) and a "stale source" label for SLC petitions and SLC building permits.
8. The report adds links: city agendas, the general plan PDF from `PlanSource`, the city permit portal, and the UDOT project page.
9. All requests go through the egress module of the rebuild (allowlist, budget, ledger, block rule).

### 11.3 Request count for one report (estimate from the layer lists above)

| Listing area | Layers queried | Requests |
|---|---|---|
| Salt Lake City | UDOT events (1, cached), UDOT Projects (1), WFRC RTP roadway (1), WFRC RTP transit points and lines (2), WFRC TIP lines (1), WFRC FLU (1), SLC DOT Street Closures (1), SLC Future Street Closures (1), SLC Planning Petitions (1), SLC Active Building Permits (1), SLC CIP (1) | 12 |
| Other Salt Lake County city | UDOT events (1), UDOT Projects (1), WFRC RTP roadway (1), RTP transit (2), TIP (1), WFRC FLU (1), plus city layer in Draper (1), South Jordan (2) or Millcreek (1) | 7 to 9 |
| Lehi | UDOT events (1), UDOT Projects (1), Lehi Road Closures (1), Lehi Encroachment Permits (1), Lehi General Plan (1), MAG roadway (1) | 6 |
| Boise | Idaho 511 events (1, cached), ITD ITIP lines and points (2), ACHD RITA projects and work zones (2), ACHD FYP roads and intersections (2), COMPASS TIP roads (1), Boise Development Tracker (1), COMPASS Entitlements (1), Boise FLU (1), Boise high-impact permits (1) | 12 |
| Other Ada County city | Same as Boise without the tracker, the Boise FLU and the Boise permits. Plus the Ada County FLU layer of that city (1). | 10 |

- The cached event calls cost 0 when the cache is fresh.
- Hosts for one Salt Lake City report: `maps.slc.gov` (5), `services1.arcgis.com` (6), `services.arcgis.com` (1), `www.udottraffic.utah.gov` (1). Each host gets 6 or fewer requests. Estimate: the report finishes in under 15 s at 1 request each 2 s for each host, with hosts in parallel.
- Estimate for the month: 2 users, fewer than 100 reports. Fewer than 1,200 requests, spread over about 12 government hosts.
- The parcel and lot data ("all official parcel data from the local GIS") is one more point query to the county parcel layer. The property-context design (section 5.1) has the layer list and the rule to leave out owner fields.

### 11.4 Fallback (Option B)

- Use Option B if a host blocks the home IP address, if a host becomes slow, or if the couple wants these items as map layers.
- The worker imports the same layers each week (ACHD RITA and the city closure layers each night). The report then sends 0 external requests.
- Cost: 0 USD. Complexity: one import job and one table for each source type.

## 12. Owner actions

1. Optional: create a free UDOT Traffic developer account and an Idaho 511 account. Request a developer key in each. Store the keys like the RealtyAPI key. Without the keys, the report has no live closure data from the state systems. Claude does not create these accounts.
2. Optional: ask Salt Lake City if the "Active Planning Petitions" and "Active Building Permits" layers still update.

## 13. Risks and limits

1. **Salt Lake City applications and permits are stale in the layers.** The current cases are only in the Accela portal and on the Open Houses page.
2. **Lehi and most Salt Lake County cities have no application layer.** The report shows the agenda link only.
3. **Building permits for single houses near a listing are mostly missing.** Right-of-way permits and new developments are the substitute.
4. **UDOT project lines contain statewide programs and many segments.** The filter rules need a test with real listings.
5. **The Lehi transportation plan layer from MAG is from 2021.** The current MAG plan layer was not found.
6. **Layers can change without notice.** UDOT moved its ePM MapServer behind a token. The hosted copy still works. The app must store the source URL and show an error when a query fails.
7. **Some layers carry personal data** (applicant names, phones, e-mails, staff names). The `outFields` allowlist removes them. A unit test checks the list.
8. **I did not read the terms of use** of the UDOT Traffic API and Idaho 511.
9. **One host (`services1.arcgis.com`) got 21 requests in this research**, one more than the task limit.

## 14. All sources

- https://www.udottraffic.utah.gov/developers/doc
- https://www.udottraffic.utah.gov/help/endpoint/event
- https://services.arcgis.com/pA2nEVnB6tquxgOW/arcgis/rest/services/Projects_as_Lines/FeatureServer/0
- https://data-uplan.opendata.arcgis.com/
- https://maps.udot.utah.gov/central/rest/services/EPM/EPM_All_Projects_as_Lines/MapServer
- https://udotinput.utah.gov/2100north
- https://511.idaho.gov/developers/doc
- https://511.idaho.gov/help/endpoint/event
- https://gisp.itd.idaho.gov/server/rest/services/GDWarehouse/Capital_Projects/FeatureServer
- https://maps.slc.gov/server/rest/services (service list)
- https://maps.slc.gov/server/rest/services/transportation/accela_Transportation/MapServer
- https://maps.slc.gov/server/rest/services/RoadClosures/Active_Road_Closures/MapServer
- https://maps.slc.gov/server/rest/services/Accela/Accela_Permits_v2/MapServer
- https://maps.slc.gov/server/rest/services/Planning
- https://maps.slc.gov/server/rest/services/Hosted
- https://www.slc.gov/planning/
- https://www.slc.gov/planning/open-houses
- https://www.slc.gov/planning/public-meetings/
- https://www.slc.gov/district4/bulletin-board/roadway-projects-and-public-way-permits-map/
- https://slco.org/engineering/roadway-engineering
- https://www.msd.utah.gov/399/Construction-Projects
- https://sslc.gov/490/Construction-Projects-Map
- https://gis2.southjordanutah.gov/server/rest/services/Planning/CapitalProjects_public/MapServer
- https://services9.arcgis.com/XRrSFvEwSsReIxuA/arcgis/rest/services/CityCapitalImprovementProjects/FeatureServer
- https://services2.arcgis.com/nAPVXppTJAHM40Se/ArcGIS/rest/services/DC_Developments/FeatureServer
- https://services2.arcgis.com/3v8WCLenemzHlYhU/arcgis/rest/services/March_2023_Development_Activity_Report/FeatureServer
- https://www.westjordan.utah.gov/community-development/development-application-and-permits
- https://gis.sandy.utah.gov/WebApplications/GISmaps.html
- https://www.gathergov.com/municipalities/draper-ut/development-pipeline
- https://www.lehi-ut.gov/departments/engineering/
- https://lehi-gis-maps-lehi.hub.arcgis.com/
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services (Lehi service list)
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Road_Closures_view/FeatureServer/1
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Road_Encroachment_Permits_WFL1_view/FeatureServer/0
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_General_Plan/FeatureServer/0
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_Subdivisions/FeatureServer/0
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services (WFRC service list)
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/2023_2050_RTP_Roadway_Projects_lines/FeatureServer/0
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/TIP_2026_2031_gdb/FeatureServer
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/Generalized_Future_Land_Use_(MAG_and_WFRC_2025)/FeatureServer/0
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/MAG_Roadway_lines_gdb/FeatureServer/0
- https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/Major_Regional_Development_Projects/FeatureServer/0
- https://gis.achdidaho.org/server/rest/services (ACHD folders)
- https://gis.achdidaho.org/server/rest/services/RITA/RITA_Public/FeatureServer
- https://gis.achdidaho.org/server/rest/services/ArcGIS_Hub/FYP_Road_Projects/FeatureServer/1
- https://gis.achdidaho.org/server/rest/services/Trakit/TRAKiT_Data/MapServer
- https://achdidaho.org/projects/achd-plans/integrated-five-year-work-plan
- https://www.achdidaho.org/projects/achd-plans/five-year-plan
- https://swidrdc.org/arcgis/rest/services/COMPASSData (COMPASS service list)
- https://swidrdc.org/arcgis/rest/services/COMPASSData/PreliminaryPlats/FeatureServer/0
- https://swidrdc.org/arcgis/rest/services/COMPASSData/TIP_Reporting_Updated/MapServer
- https://swidrdc.org/arcgis/rest/services/COMPASSData/CommonFeatures/FeatureServer
- https://services6.arcgis.com/2S9FP4vfcUQQ8G1T/arcgis/rest/services
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services (Boise service list)
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/Development_Tracker_Open_Data/FeatureServer/0
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/PDS_Planning_Permits/FeatureServer/160
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/FutureLandUse/FeatureServer/0
- https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services (Ada County service list)
- https://services1.arcgis.com/AutSHdEbRDZToajo/arcgis/rest/services (Meridian service list)
- https://pdsonline.cityofboise.org/pdsonline/Monthly.aspx
- https://www.arcgis.com/sharing/rest/search (ArcGIS Online item search, used to find layers)

## Verification

Date of check: 2026-11-14. A second agent checked the ten main claims against the primary sources. The agent sent read requests to the government GIS hosts and read the UDOT and Idaho 511 documentation pages. Request counts: `maps.slc.gov` 14, `services1.arcgis.com` 14, `services.arcgis.com` 5, `gis.achdidaho.org` 5, `swidrdc.org` 3, `services5.arcgis.com` 7, `www.arcgis.com` 1.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | UDOT Traffic event endpoint: free key, ten calls every 60 seconds, the listed fields | Confirmed | The endpoint page lists `key` as required and shows all the named fields. `EventType` values are `roadwork`, `closures`, `accidentsAndIncidents`. The rate-limit text ("Ten calls every 60 seconds") is on the developer page, not on the endpoint page. https://www.udottraffic.utah.gov/help/endpoint/event and https://www.udottraffic.utah.gov/developers/doc |
| 2 | UDOT `Projects_as_Lines`: no token, data edit 2026-11-14, 765 segments and 7 projects at 1 mile | Confirmed | No token. `dataLastEditDate` 2026-11-14 17:12 UTC. With `pin_stat_nm IN ('Under Construction','Advertised','Active','STIP')` the count is 765 and there are 7 distinct `pin` values. Two of the 7 are statewide STIP programs (pins 18818 and 18819). With no status filter the count is 6,120 segments and 64 projects. The filter leaves out the status "Awarded". https://services.arcgis.com/pA2nEVnB6tquxgOW/arcgis/rest/services/Projects_as_Lines/FeatureServer/0 |
| 3 | Idaho 511 events: same schema as UDOT, key, ten calls every 60 seconds | Corrected | Key and rate limit are correct. The schema is not the same. Idaho has 28 fields. It shares 26 core fields with UDOT and adds `Cause` and `FunctionalClass`. Idaho does not have `EventCategory`, `County`, `Location`, `MPStart`, `MPEnd`, `ExpectedImpact` and four other UDOT fields. https://511.idaho.gov/help/endpoint/event and https://511.idaho.gov/developers/doc |
| 4 | ACHD RITA: 456 current, 114 pending, `START`, `FINISH`, `PERMITNO`, last edit 2026-11-13 | Confirmed | Counts match. Newest `last_edited_date` 2026-11-13 23:00 UTC. Newest `START` 2027-01-30. Extra fact: 116 of the 456 "Current Projects" have `FINISH` before 2026-11-14. The end-date filter is necessary. https://gis.achdidaho.org/server/rest/services/RITA/RITA_Public/FeatureServer |
| 5 | Boise Development Tracker: 984 records, `RecordType`, `Status`, `NextHearingDate`, edit 2026-11-14 | Confirmed | 984 records. `dataLastEditDate` 2026-11-14 14:31 UTC. 324 records at 1 mile from the test point. Extra fact: only 14 of 984 records have a `NextHearingDate`. `schemaLastEditDate` is equal to `lastEditDate`. This probably shows a full reload each day (estimate). https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/Development_Tracker_Open_Data/FeatureServer/0 |
| 6 | COMPASS Entitlements: all Ada County cities, the listed counts, newest application 2026-11-02 | Confirmed | Boise 219, Meridian 176, Kuna 93, Eagle 78, Star 69, Ada County 41, Garden City 37. Total 1,066. Newest `appdate` 2026-11-02 (Meridian). Extra facts: Eagle newest 2026-06-17, Ada County newest 2026-06-25. Only 82 records have an `appdate` in the last 12 months. Status values include "Approved" 411 and "Built" 90, so the app must filter on `status`. https://swidrdc.org/arcgis/rest/services/COMPASSData/PreliminaryPlats/FeatureServer/0 |
| 7 | SLC Active Planning Petitions: 79 records, newest applied date 2025-11-05, applicant phone and e-mail | Confirmed | 79 records, all `ApplicationStatus` "Active". `freshFromSQL_AppliedDate` 1986-05-22 to 2025-11-05. Fields include `freshFromSQL_ApplicantPhone`, `freshFromSQL_ApplicantEmail`, and parcel owner name and address fields. https://maps.slc.gov/server/rest/services/Accela/Accela_Permits_v2/MapServer/3 |
| 8 | SLC transportation service: current and future closure layers, "updated nightly" | Corrected | The service description is "Transportation permits from accela updated nightly". The layers exist. But every query to layers 0, 2, 6 and 7 failed on 2026-11-14 (HTTP 400 "Unable to complete operation" or 500 "Error performing query operation"). This includes count, ID, attribute and point queries. The report did not test this server. A working substitute is `RoadClosures/Active_Road_Closures/MapServer/1`: 36 records, fields `PermitNumber`, `fullClosure`, `StartDate`, `EndDate`, `ClosureType`, `StAddr`, earliest `EndDate` 2026-11-14. https://maps.slc.gov/server/rest/services/transportation/accela_Transportation/MapServer and https://maps.slc.gov/server/rest/services/RoadClosures/Active_Road_Closures/MapServer/1 |
| 9 | Lehi closures and encroachment permits (267), both edited 2026-11-02, no application layer | Confirmed | Encroachment permits 267, `dataLastEditDate` 2026-11-02. Closures 301 records, `dataLastEditDate` 2026-11-02. Newest `BeginDate` 2026-11-02 in both. The Lehi organization lists 37 services. None is a development-application layer. An ArcGIS Online search found none. https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Road_Encroachment_Permits_WFL1_view/FeatureServer/0 |
| 10 | WFRC future land use 2025: Salt Lake County and Utah County including Lehi, each polygon has `PlanSource` | Corrected | The layer covers more counties: Salt Lake 545, Utah 384, Davis 236, Weber 245, Summit 85, Wasatch 80, Box Elder 59 (total 1,634). Lehi polygons link to the Lehi 2022 General Plan PDF. Not every polygon has a link: 98 polygons have an empty `PlanSource`. All 58 Salt Lake City polygons, 36 of 51 unincorporated Salt Lake County polygons, and 4 of 23 Herriman polygons have no link. `dataLastEditDate` 2025-09-17. https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/Generalized_Future_Land_Use_(MAG_and_WFRC_2025)/FeatureServer/0 |

### Calculation check

- Section 11.3 request counts: Salt Lake City 12, other Salt Lake County city 7 to 9, Lehi 6, Boise 12, other Ada County city 10. The sums are correct.
- Error: section 11.1 says "5 to 12" requests for each report. Section 1 and section 11.3 give 6 to 12. The correct range is 6 to 12.
- Error: section 11.3 says `services1.arcgis.com` gets 6 requests for one Salt Lake City report. The listed layers on that host are RTP roadway (1), RTP transit (2), TIP (1) and FLU (1). The correct count is 5. The total of 12 does not change: `maps.slc.gov` 5, `services1.arcgis.com` 5, `services.arcgis.com` 1, `www.udottraffic.utah.gov` 1.
- Monthly estimate: fewer than 100 reports at 12 requests is fewer than 1,200 requests. Correct.
- Section 9.2 test results: Boise tracker 324 and ACHD RITA 10 at 1 mile. Both confirmed.

### Weakest part of the recommendation

- The Salt Lake City city-level sources are the weak part. On 2026-11-14:
  - The two closure layers (`accela_Transportation` 6 and 7) did not answer any query.
  - The petition layer and the building-permit layer are stale.
  - The CIP layer is probably old.
- Result: in the primary area, 4 of 5 Salt Lake City city layers give no current data. Only `Active_Road_Closures/1` works and is current.
- Other failure modes:
  - Each report depends on 4 to 6 government hosts. Any host can fail or change without notice.
  - The UDOT status filter can miss "Awarded" projects.
  - The Salt Lake City plan link from WFRC `PlanSource` is empty.

### Decision

The recommendation (Option A) stays correct with these changes:

1. For Salt Lake City, replace `accela_Transportation` layers 6 and 7 with `RoadClosures/Active_Road_Closures/MapServer/1`. The Salt Lake City report then has 11 requests.
2. Keep the petition and building-permit layers with the "stale source" label. Alternatively, remove them until the city confirms that they update.
3. For Salt Lake City, link to the city general plan page directly. The WFRC `PlanSource` field is empty for Salt Lake City.
4. Add "Awarded" to the UDOT active-status filter. Remove the statewide STIP programs.
5. Filter COMPASS Entitlements on `status` (leave out "Built", "Denied", "Withdrawn").
6. Make a failed layer visible in the report. Do not hide it. The `accela_Transportation` failure shows that this is necessary.
