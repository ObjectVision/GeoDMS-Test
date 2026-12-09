# RSopen v2026.12 regression tests (t643 and t642)

This project is RSopen, the open version of the RuimteScanner land use model (ObjectVision/RSopen), at tag v2026.12: commit 9081295e on main, the version of the accepted run of December 2026. GeoDMS-Test runs it as t643, next to t641 (RSopen 2025 H2) until t641 is retired.

The test is meant to exercise all mechanics of the model for the whole of the Netherlands, so that the memory pressure of a national run is part of it, in a run of acceptable length. Plausible results are not the goal.

t643 is national and takes hours and about 250 GB of commit, so it is in the heavy tier of batch/full.py: a standard round leaves it out, `-heavy` (for instance monthly) or a `-tests` filter that names it runs it. t642 is its small sibling for every round: the same chain, settings and measurement for the province of Noord-Holland (ModelParameters/StudyArea), in a project folder of its own, so that the functionality is tested after every build.

## What the test changes against v2026.12

| file | change | why |
|---|---|---|
| cfg/Regression_test.dms | the root of cfg/main.dms with its includes pointing to ../main, without the containers CommitChecks, WriteAllocatie and BatchOndersteuning, plus the container RSopen_Meting with the measurement of t643 and t642 | the test requests its items here; the three containers are shortcuts for the GUI and the RSopen batch scripts |
| cfg/main/ModelParameters.dms | Model_FinalYear 2050 instead of 2060 | two sight years, 2040 and 2050, so the second reads the state of the first from its tifs |
| cfg/main/ModelParameters.dms | SectorAllocRegioTabel with all six sectors: Wonen and Werken per Stadregio, Pendelregio and Provincie as in the release, then Verblijfsrecreatie, Zon, Wind and Landbouw per Provincie; the later sequences of the Stadregio rows follow Default_NrOfIters instead of a fixed 5 | the release allocates only Wonen and Werken; Verblijfsrecreatie, Zon and Wind take their rows from the release's commented lines, Landbouw its row from the NL2120 branch |
| cfg/main/ModelParameters/Advanced.dms | Default_NrOfIters 3 instead of 15 | covers the first iteration and the later ones, in which rejected cells leave the availability (IterVanafWaarWeAfgewezenCellenUitsluitenInAlloc is 1) |
| cfg/main/Templates/Allocatie/IterSubsector_T_Wind.dms | the cut-off of wind falls back to 0 when the turbine sites in a region cannot meet its rest claim, as in the other sectors since ObjectVision/RSopen#593 | in v2026.12 that fallback is empty, so wind places nothing in such a region; the turbines of the base year are written off by 2050, the map of their year of commissioning is then empty and its IntegrityCheck fails |
| cfg/main/Templates/Allocatie/IterSubsector_T_Wind/StempelProcedure.dms | RC_coords is declared arc instead of poly | points2sequence gives arc; GeoDMS 20.31 warns that the declaration differs and GeoDMS 21 will refuse it; only the bounds are used, so the result is the same |
| cfg/main/SourceData/Energie/Wind.dms | jaartal_ingebruikname, the year of commissioning per cell, is the start year of its turbines in Windstats, weighted by capacity and rounded to whole years, instead of 2020 for every cell with capacity; a cell with capacity but without a start year fails its IntegrityCheck | with 2020 for every turbine and a write-off period (WindmolenAfschrijving) of 20 years, all turbines of the base year stood in 2040 and were gone in 2050; with the real start year they are written off as they age |
| cfg/main/BaseData/StateBasisjaar.dms | the fingerprint of the base year state gets the key wind_startjaar with the version key Startjaar_Versie, only when the wind sector allocates | a decoupled state written with the year 2020 is not read back for the real start years |
| cfg/main/SourceData/Energie/Wind.dms, cfg/main/Templates/Claims/ZichtjaarXScenarioxAllocRegios.dms | Vermogen_BuitenStand counts per province the capacity of the Windstats turbines outside the base year state, outside the CompactedAdminDomain or the study area, such as the parks in the IJsselmeer (1,003 MW for the Netherlands); Wind_T/BestaandBuitenStand subtracts it from the wind claim on the divisions Provincie and NL, also from the fixed claim of study area Friesland | the claim counts all capacity on land and inland water, the state only the turbines in the CompactedAdminDomain, so the allocation placed that capacity on land a second time |
| cfg/main/Templates/VariantData_T/Wind_restricties/Statisch.dms, cfg/main/SourceData/Energie/Analysekaarten/RES_4_elektriciteit_infrastructuur.dms | the buffer around high-voltage lines takes the lines themselves instead of the 1 m strip geometry_simpl, which is removed | the strip is a polygon declared as arc and buffered with bg_buffer_linestring, which GeoDMS 21 will refuse; the buffer becomes about 1 m narrower |
| cfg/main/Geography/CreateTiles.dms, cfg/main/Templates/BaseData/Zonneladder/Simplify_T.dms, cfg/main/SourceData/RegioIndelingen.dms, cfg/main/SourceData/Vastgoed/BAG/AfleidingPandtype.dms | points2polygon instead of points2sequence for the geometry declared poly: the tiles, the convex hull of the solar ladder, the bounding box of the Netherlands and the rectangles of the building type derivation | points2sequence gives arc, which GeoDMS 20.31 warns about and GeoDMS 21 will refuse; points2polygon assembles the same points in the same order as a polygon, so the result is the same |
| cfg/main/ConfigSettings.dms | added; in RSopen this file is machine specific and not in git; Overridable also holds Test_StudyArea (default Nederland) and Test_Id (default t643) | default paths under %SourceDataDir%, which batch/full.py overrides per machine, and the settings that tell t642 from t643 (GEODMS_Overridable_Test_StudyArea, GEODMS_Overridable_Test_Id) |
| cfg/main/ModelParameters.dms | StudyArea is expand(., '%Test_StudyArea%') instead of 'Nederland' | t642 runs the same config for Noord-Holland |
| cfg/Regression_test.dms and the 16 files that buffer a polygon | every dms_buffer_multi_polygon goes through the string parameter BufferMultiPolygon: dms_buffer_multi_polygon from GeoDMS 20.24, geos_buffer_multi_polygon (same arguments) before; the root demands 20.20 instead of 20.24 | the test runs on builds 20.20 to 20.23 too, which lack only dms_buffer_multi_polygon; a string keeps an older build from parsing the name. 20.23.1 gives all 39 values of 20.24.2 exactly; 20.20 and 20.21 move the allocation by at most 0.53 %, taken to be the spatial index before 20.22.1 (GeoDMS #1289, reference epoch 20.20.0 in references.json). Before 20.20 the other dms_ polygon operators are missing as well |

## The steps

batch/full.py runs the chain of the production script batch/RunAllocatie.ps1 of RSopen, every step in its own GeoDmsRun: a step reads files the previous step wrote, and GeoDMS binds a file it reads when it loads the config. StandAllocatieOntkoppeld and VariantDataOntkoppeld are TRUE in every step.

t643 was part of a full run from its first green run on the test machine, OVSRV05, on 7 December 2026, until it moved to the heavy tier later that day; its references in batch/generic/references.json come from that machine. t642 runs the same rows with its own prefix (t642_1_RSopen_BaseData_Run1 and so on).

| row | item | time (min) | peak commit (GB) |
|---|---|---|---|
| t643_1_RSopen_BaseData_Run1 | /WriteBasedata/Generate_Run1 | 3 | 30 |
| t643_1_RSopen_BaseData_Run2 | /WriteBasedata/Generate_Run2 | 3 | 27 |
| t643_1_RSopen_BaseData_Run3 | /WriteBasedata/Generate_Run3 | 11 | 50 |
| t643_2_RSopen_VariantData_Run1 | /WriteVariantData/per_Variant/BAU/Generate_Run1 | 8 | 33 |
| t643_2_RSopen_VariantData_Run2 | /WriteVariantData/per_Variant/BAU/Generate_Run2 | 10 | 66 |
| t643_3_RSopen_Allocatie_Y2040 | /Allocatie/WLO_hoog_BAU/Zichtjaren/Y2040/Impl/Generate | 22 | 248 |
| t643_3_RSopen_Allocatie_Y2050 | /Allocatie/WLO_hoog_BAU/Zichtjaren/Y2050/Impl/Generate | 22 | 252 |
| t643_4_RSopen_Uitkomsten | /RSopen_Meting/result_json | 0.2 | 4 |

The times and the peaks (the peak committed memory of the report) are from a national run of t643 through full.py with GeoDMS 20.31.0.m on 7 December 2026, on a machine with 128 GB RAM and a commit limit of 616 GB; the whole chain took 79 minutes. The allocations commit far more than the RAM, so a machine with less RAM needs a page file that brings its commit limit well above 250 GB, and it will run slower. The timeouts in batch/generic/profiler.py allow for that. On OVSRV05, with 64 GB RAM and a commit limit of 455 GB, the same chain took 133 minutes on 7 December 2026: base data 4, 3 and 13 min, variant data 14 and 11 min, each allocation 45 min at about 244 GB committed, the measurement 19 s.

t642 (Noord-Holland) took 25 minutes on OVSRV05 with 20.31.0.m on 8 December 2026, its first run: base data 72, 131 and 228 s (peak commit 19, 2 and 13 GB), variant data 90 and 375 s (17 and 10 GB), each allocation 310 s at 42 GB, the measurement 5 s. Its references come from that run. The allocation still commits 42 GB for one province, so a machine for the standard round needs a commit limit well above that.

The first step removes the project folder under LocalDataDirRegression, so every round starts from the source data.

The measurement reads only written files: the base year state from BaseData and the state of 2040 and 2050 from the tifs of the allocation. Per year it reports the dwellings, the jobs, the building footprint of housing, work and holiday homes in hectares (not rounded), the number of holiday home objects, the capacity of wind and solar in MW and the hectares of agriculture over all agricultural classes (the quantities of t641), and per sight year the number of cells the state assigns to each sector. The test id in the result file and in the reference path comes from ConfigSettings/Overridable/Test_Id.

## Source data and requirements

The config reads its source data from three folders with the layout of the Object Vision Stack: RSopen, RS_Landbouw and RSopen_Priv. batch/full.py points the parameters RSo_DataDir, RS_Lb_DataDir and PrivDataDir of ConfigSettings/Overridable to RegressionTestsAltSourceDataDir/RSopen_v2026H2/RSopen, /RS_Landbouw and /RSopen_Priv, so that t641 keeps its 2025 data.

The MMD stores in these folders have the form of GeoDMS 20.29 and later, with the extension .mmddata on every data file (GeoDMS #1349). A build before 20.29 cannot read them, so builds 20.20 to 20.28 read a copy with the old file names: RSopen_v2026H2_pre2029, next to the original. batch/make_pre2029_data.py makes that copy with hard links, so it takes no extra disk space; run it again after every new copy from the Stack. The config itself demands 20.24 or newer (IntegrityCheck on its root), and an older build is reported as not run for t642 and t643. On 8 December 2026 t642 gave the same 39 values on 20.25.0 to 20.31.0; 20.24.2 differs in 2040 and 2050 by at most 0.27 %, because the loose quadtree of 20.25.0 (GeoDMS #1292) visits overlapping polygons in another order, so 20.24.x has a reference epoch of its own. Copy the three folders from the Stack as they are since 7 December 2026, when its stores were converted to this form.

Copy them to a folder of their own instead of reading the Stack folder directly: the Stack client can replace a file at any moment, and it downloads a placeholder only when it is read, which makes the first run slow and its times worthless. Then check the copy against the Stack, because the Stack client leaves out two kinds of files without a message:

- files whose name starts with a dot, as long as Ignore hidden files is on (ignoreHiddenFiles=true in stack.cfg, the default). Every fss store then misses its root file .dmsdata, and BaseData_Run3 stops on OpenFile('.../Vastgoed/PHN_20230101.fss/.dmsdata'). The root files exist only for the PHN stores and the three stores in Omgeving/ODs_Buurten; the two NVM WP4.fss stores have none and need none.
- files larger than 4 GiB, which stayed placeholders on OVSRV05 until they were made available offline by hand: Grondgebruik/BGT/20260819.mmd/geometry.mmddata.seq and Grondgebruik/BRT/top10nl_Compleet-20260601.gpkg.

A hash comparison with the Stack folder does not find the first kind, because the Stack misses those files too: compare the number of files and the bytes per folder with a machine where t643 runs green.
