# Network model regression tests (t406 to t409)

The configuration of a network model for accessibility, with the settings of a regression test. The model calculates, for every pair of an origin and a destination area and for every departure moment, the options by walking, cycling, car and public transport (chains of a leg to a stop, a ride on the timetable, and a leg from a stop), and merges the options of several components. The test runs the whole production flow for the Wijk areas of one province, so that the run takes less than an hour and a build of GeoDMS can be compared with a previous build step by step.

The tests are part of a full run since the first green run of t406 on the test machine, OVSRV05, on 7 December 2026; the references in `batch/generic/references.json` are per test. Four tests use this project, each in a project folder of its own in LocalData. They need source data that is not in this repository (see Source data).

| Test | Tier | What it runs |
| --- | --- | --- |
| t406 | heavy (`full.py -heavy`) | The steps below for the Wijk areas of Utrecht with four departure moments (07:00, 07:15, 07:30 and 07:45), each step a GeoDmsRun of its own. |
| t407 | every round | The same steps, settings and measurement with two departure moments, 07:00 and 07:15 (`NetworkModel_RegressieTest_v2_1moment`; it had one moment until 24 December 2026). |
| t408 | every round, sets E, G and H with `-heavy` | One OD pair, from Wijk 02 of Amersfoort (WK030702) to the Wijk Binnenstad of Utrecht (WK034406), a pair with options with a train ride in every public transport component and ten car routes at 07:00, with eight sets of settings, each run by the batch script of the model (`NetworkModel_RegressieTest_v2_odpair`). |
| t409 | heavy (`full.py -heavy`) | All Wijk areas of the country as origins and destinations, with the chains from all stops, for one departure moment, 07:00, run by the batch script of the model (`NetworkModel_RegressieTest_v2_country`). |

t408 and t409 run on Windows only, because the batch script is a cmd script.

## What differs from the model

This project is a copy of the `cfg` and `data` folders of the model, with these changes:

| File | Change |
| --- | --- |
| `cfg/main/ConfigSettings.dms` | Neutral default folders, and the settings `Test_Province` (default Utrecht), `Test_NrMoments` (default 4) and `Test_Id` (default t406, the test the measurement is for), which the environment variables `GEODMS_Overridable_Test_Province`, `GEODMS_Overridable_Test_NrMoments` and `GEODMS_Overridable_Test_Id` replace; batch/full.py sets 2 moments and t407 for t407. The settings `Test_OD_Origin`, `Test_OD_Destination`, `Test_OD_DepartureTime`, `Test_OD_MergeCriteria`, `Test_MinimiseCriteria`, `Test_ChainParetoTimeEpsilon`, `Test_CarFrontEpsilon`, `Test_CarTD_Search`, `Test_MaxStopBlockSize`, `Test_ParetoLegs_R`, `Test_OriginStopsOnly` and `Test_Set` hold the values of the model for the settings that t408 and t409 change, again replaced by an environment variable `GEODMS_Overridable_<name>`. An empty OD pair is `none`, because GeoDMS does not replace an empty placeholder. |
| `cfg/main/ModelParameters.dms` | Analysis moment Y2026, origin set and destination set `Wijk_enkele_Prov` with the province of `Test_Province`, the number of departure moments `NrDepartureMoments` (the first 1 to 4 of the minutes 0, 15, 30 and 45), and the settings `OD_Origin`, `OD_Destination`, `OD_DepartureTime`, `OD_MergeCriteria`, `MinimiseCriteria`, `ChainParetoTimeEpsilon`, `CarFrontEpsilon`, `CarTD_Search`, `MaxStopBlockSize`, `ParetoLegs_R` and `PT_Chains_OriginStopsOnly` from the `Test_` settings of ConfigSettings, whose defaults are the values of the model, except `PT_Chains_OriginStopsOnly`, which is TRUE. |
| `cfg/main/SourceData/RegioIndelingen.dms` | The units `Wijk/Enkele_Prov` and `Wijk/Enkele_Prov_dest`: the Wijk areas of one province, as the Buurt areas have them. |
| `cfg/main/ModelParameters/Impl.dms` | The tag of the file names for a selection of one province, for the Wijk areas too. |
| `cfg/main/ExportSettings.dms` | The calls of git are removed. |
| `cfg/main.dms` and `cfg/main/RegressionTest.dms` | The container `t406_NetworkModel`: the pointer to the output folder of a step, and the measurement of the test. |
| `cfg/main.dms`, `cfg/main/NetworkSetup.dms`, `cfg/main/NetworkSetup/PublicTransport_Prep.dms`, `cfg/main/SourceData/GTFS/LoadFeeds.dms` and `cfg/main/SourceData/OSM.dms` | The status files that the model writes for its scripts in `batch/log` (the checks, the output folder and its blocks, the car caches, the chain blocks still to do and the caches of GTFS and OSM) go to `batch_log` in the project folder in LocalData, so that a run writes nothing in the working copy of this repository. |
| `cfg/main/NetworkSetup.dms` | `GenerateOutput/OutputDir_ForBatch` has `/t406_NetworkModel/Write_OutputDir` as explicit supplier, so that a run of the batch script, which asks for that item for every component and merge, also writes the pointer to the output folder that the measurement reads. |
| `batch/UpdateAll.cmd`, `batch/WriteChainBlocks.ps1`, `batch/WriteOutputBlocks.ps1`, `batch/ShowGeoDmsErrors.ps1` | The batch scripts of the model, with which t408 and t409 run it. They write their logs and status files to `batch_log` in the project folder in LocalData, which `GEODMS_DIRECTORIES_LOCALDATAPROJDIR` names (the script stops without it), instead of to `batch\log` beside `cfg`. `GEODMS_EXE` names the GeoDmsRun to use. Their comments leave out the references to the issues and pages of the repository of the model. |
| All files | Descr, comments and the texts of the fare tables leave out the references to the issues and pages of the repository of the model and the names of organisations; the `URL` property of the fare table that pointed there is removed. |

The documentation and the license file of the model are not part of this copy.

`PT_Chains_OriginStopsOnly` limits the step that builds the public transport chains to the stops where a walking or cycling leg of the origins ends, in blocks of `MaxStopBlockSize` stops, instead of all stops of the timetable. It leaves a run for all origins of the country unchanged, because it is FALSE there; t409 runs with FALSE, as a production run of the country does.

## The steps

Every row is a GeoDmsRun on `cfg/main.dms` in its own process, with the settings of the test in its environment, as the production flow runs them. The first row clears the project folder in LocalData and the first output row clears the output folder, so that every run starts from the source data.

| Row | Items requested | What it does |
| --- | --- | --- |
| `t406_1_1` | `/MakeUnlinkedData/Step1_Sources/OSM_Network` | The street network of the OpenStreetMap extract, as a cache. |
| `t406_1_2` | `/MakeUnlinkedData/Step1_Sources/GTFS_Feed` | The timetable of the feed for the analysis day, as a cache. |
| `t406_2` | `/MakeUnlinkedData/Step2_PrePostTransport/Generate_All` | The walking and cycling legs to and from the stops, for the origins and destinations. |
| `t406_3` | `/MakeUnlinkedData/Step3_PT_Chains/Generate_ToDo` | The chains by public transport, per block of stops, for the stop blocks that the origins reach. |
| `t406_4` | `/MakeUnlinkedData/Step4_DirectCar/Generate_All` | The car trips, with the time-dependent travel times of the licensed speed profiles. |
| `t406_5_1` to `t406_5_6` | `/NetworkSetup/GenerateOutput/Generate_Output` | The output of the components WW, CC, Car, W_PT_W, Crm_PT_W and Crm_PT_ovfC. |
| `t406_6_1` to `t406_6_7` | `/NetworkSetup/GenerateOutput/Generate_Output` | The seven merges of `ModelParameters/MergeVariants`, which write the counts per origin block. |
| `t406_7_1` to `t406_7_7` | `/NetworkSetup/GenerateOutput/OD_Counts_FromFiles/Generate` | The counts over all origin blocks of every merge, read from the files that the merge wrote. |
| `t406_8` | `/t406_NetworkModel/result_json` | The measurement: the counts of every output, and the size of the run. |

An output step requests `/t406_NetworkModel/Write_OutputDir` first, which writes the output folder of the step (its name holds a hash of the settings) to `batch_log/output_dir_<name>.txt` in the project folder. A component writes its counts, `od_tellingen.csv` and `unieke_od_tellingen.csv`, in the same step. A merge writes only the counts per origin block, so the counts over all blocks come from a step of their own, as the production flow has them, in a GeoDmsRun after the merge: GeoDMS binds the files that a config reads when it loads the config. The measurement reads the two files from the output folder of every step.

## The measurement

`t406_8` writes `t406_8_NetworkModel_Results.result.json` (schema 2, kind `reference_comparison`) with these metrics: the number of origins, destinations, origin blocks, stops in the timetable, stops that the origins reach and stop blocks, and for each of the thirteen outputs the number of rows, of unique OD pairs and of unique OD pairs with a public transport chain, over all departure moments. The last two metrics of the size are the number of outputs without any OD pair and the number of outputs whose files hold another number of rows than their `od_tellingen.csv`; both are 0 when every component and every merge has counts and every file was read. With the chains from all stops (`Test_OriginStopsOnly` FALSE, as in t409) the stops that the origins reach are 0: the model counts them for the chains from the origin stops only.

Next to the counts, the measurement reads the output files themselves (`PerBlock/tt_<moment>_<n>of<N>.parquet`), as t405 does: per output the number of rows (`count_tt`), the mean travel time in minutes (`mean_tt`), the median travel time in whole minutes (`median_tt`), the rows with a travel time under 15 minutes (`rows under 15 min`) and, for the outputs with a price column, the mean price in euro (`mean_price`). WW, CC and Car have no price column, because the merge computes their price. A component writes its times in whole seconds and a merge in minutes; the measurement converts both to minutes. The departure moments of an output are those in the header of its `od_tellingen.csv` (`alle` for WW and CC). For the three public transport components the measurement also counts the `dominated rows`: rows that another row of the same OD pair beats or equals on both price and travel time, which a Pareto front does not keep. It must be 0.

The intermediate steps have metrics of their own, read from their caches in `IntermediateResults`: the legs of each base set (`Legs Org2Stops_Walking` and the others), the chains over all stop blocks (`Public transport chains`), and per departure moment the routes and their mean travel time in the car cache (`Car cache TD07h00m rows`, `Car cache TD07h00m mean_tt`). A difference in an output can so be traced to the step that caused it.

t409 adds the steps that a second, identical call of `batch/UpdateAll.cmd` calculated (`SecondCall`), which must be 0: every output of the first call must be found complete.

## t408: one OD pair with eight sets of settings

t408 runs `batch/UpdateAll.cmd all -variant all` once per set of settings, A to H, for the OD pair of the test and one departure moment, 07:00. In OD mode the model has one origin block, and it also writes the routes of every option to `PerBlock/od_<moment>.gpkg` (layers `od_options`, `od_parts` and `od_links`). After each call a GeoDmsRun requests `/t406_NetworkModel/t408_ODPair/Write`, which writes `t408_<set>_options.csv` to the results folder: a line per option of the pair in each of the thirteen outputs, with its travel time in minutes and its price in euro, the output folder of each output, and per component the rows of the three layers. The last step, `batch/network_tests.py t408` of the suite, reads the eight files and writes `t408_9_ODPair_Results.result.json`.

The values of set A are compared with the references: per output the number of options, the fastest and the slowest, for the public transport components also the cheapest and the dearest, the rows of the layers, and the dominated options, which must be 0. Each other set changes one setting against A and is measured by the number of outputs that break what the setting may change, which must be 0:

| Set | Setting | What may change |
| --- | --- | --- |
| A | the settings of the model, with `OD_MergeCriteria` Price,Time,Car,Bike | the reference |
| B | `OD_MergeCriteria` Price,Time | each merge option of B is also one of A |
| C | `OD_MergeCriteria` Time | the fastest option of each merge is that of A, or at most 1 % faster |
| D | `MinimiseCriteria` Time | the fastest option of A per public transport component is at most 1 % slower than that of D, and not dearer |
| E | `ChainParetoTimeEpsilon` and `CarFrontEpsilon` 0 | per public transport component and Car at least as many options as A, with the fastest and the cheapest within 1 % of A |
| F | `CarTD_Search` scalar | one car route, and A has a car route at most 1 % slower |
| G | `MaxStopBlockSize` 52 instead of 104, with an `OutputLabel` of its own | the options of the public transport components are those of A |
| H | `ParetoLegs_R` FALSE | per public transport component the same shortest travel time as A, at a price that is not lower |

A standard round runs sets A, B, C, D and F. Sets E, G and H are in the heavy tier (`_HEAVY_TESTS` in `batch/full.py`): they run with `-heavy`, or with a `-tests` filter that names them, such as `t408_5`, because the eight sets together take more than an hour. `network_tests.py` compares a heavy set only when its file was written in the same round as that of A, and otherwise leaves its values out.

A component without options in set A, such as walking for a pair further apart than the walking range, counts 0 options and has no further values; set A must have options for the car and for every public transport component, or the step fails. The pair Amersfoort Wijk 02 to Utrecht Binnenstad has at 07:00 ten car routes, four options in W_PT_W and in Crm_PT_W and two in Crm_PT_ovfC, each with a train ride, and none for walking and cycling, which do not reach that far. With ten car routes set F, which keeps one, differs from A, and set E finds 87 options over all outputs against 78 for A. Sets G and H give the options of A: G because the size of a stop block may not change the result, and H because `ParetoLegs_R` only decides between routes of a ride with the same travel time, and for this pair that choice changes no option. For this pair H therefore checks only that the shortest travel times stay the same, not that the setting works. In the output of t407 for 07:00, switching it off changed the options of 2 of the 6,397 pairs of the province with a public transport option, each one option of Crm_PT_W that became a cent dearer at the same travel time, and neither pair has options in W_PT_W, which set A requires (25 December 2026).

## What the steps cost

Measured once with GeoDMS 20.31.0.m on a machine with 32 logical processors and 128 GB of memory, which also ran another job during part of the time, for the province of Utrecht with 4 departure moments: 222 Wijk areas as origins and as destinations in 7 origin blocks, 50,491 stops in the timetable, of which 3,774 are reached by the origins, in 37 stop blocks. The time is the duration of the GeoDmsRun including the load of the configuration, the memory is the highest commit of the process and its child processes, both as the profiler of the harness samples them once per second.

| Row | Time (s) | Peak commit (GB) |
| --- | ---: | ---: |
| `t406_1_1` | 82 | 24.1 |
| `t406_1_2` | 297 | 5.5 |
| `t406_2` | 199 | 12.2 |
| `t406_3` | 292 | 7.4 |
| `t406_4` | 1,574 | 6.1 |
| `t406_5_1` | 57 | 13.0 |
| `t406_5_2` | 36 | 4.7 |
| `t406_5_3` | 11 | 4.2 |
| `t406_5_4` | 19 | 4.3 |
| `t406_5_5` | 17 | 4.4 |
| `t406_5_6` | 16 | 4.4 |
| `t406_6_1` to `t406_6_7` | 142 together (16 to 27 each) | 4.1 |
| `t406_7_1` to `t406_7_7` | 28 together (4 each) | 2.0 |
| `t406_8` | 8 | 2.0 |
| All rows | 2,778 (46.3 minutes) | 24.1 |

The car caches (`t406_4`) take 57 percent of the time, and they grow with the number of departure moments. With `Test_NrMoments` 3 instead of 4 the total is expected to be about 40 minutes (derived from the time of the car step per moment, not measured). The street network (`t406_1_1`) needs the most memory. The time limits of the rows in `TEST_TIMEOUTS` (`batch/generic/profiler.py`) are five times the measured times.

On OVSRV05 (64 GB of memory) the same run took 2,955 seconds (49.3 minutes) with GeoDMS 20.31.0.m on 7 December 2026, the car caches 1,923 of them, and gave the same 46 values as the run above.

With the measurement of 24 December 2026 (median, rows under 15 minutes, dominated rows and the intermediate steps) t406 took 3,224 seconds (53.7 minutes) on OVSRV05 on 25 December 2026, with the local msbuild of main 9049665a5 (sources of 21.0.0), the car caches 2,062 of them and the chains 361. All 83 values that the references of 20.31.0.m already had were equal; the measurement adds 41 values.

t407 with two departure moments took 2,025 seconds (33.8 minutes) on OVSRV05 on 24 December 2026, with the local msbuild of main 9049665a5 (sources of 21.0.0): the sources 134 and 287 s, the legs 123 s, the chains 203 s, the car caches 996 s, the six components 153 s together, the merges 72 s and their counts 38 s together, the measurement 18 s. The car caches take about twice the time of one moment (490 s on 8 December), the other steps hardly more. The street network commits the most, 22.0 GB, and the output of WW 12.2 GB.

t407, with its two moments, also ran once with the chains from all stops (`GEODMS_Overridable_Test_OriginStopsOnly=FALSE`) on 25 December 2026: 117 of the 120 values were those of the run with the chains from the origin stops. Only the stop blocks (500 instead of 37), the chains (69,718,054 instead of 7,889,633) and the stops that the origins reach (0 instead of 3,774) differed, and the chain step took 2,078 s instead of 203 s.

t408 took 77 minutes in the same setting on 25 December 2026, nearly all of it in the eight calls of `UpdateAll.cmd`: set A 1,348 s, which makes the source caches, the legs, the chains and the car cache, and then B 172, C 179, D 652, E 679, F 185, G 750 and H 628 s. D, E and H change a setting of the chains, so their calls make the legs and the chains again, and E also the car cache; G makes the chains again in smaller portions; F makes only the car cache again; B and C only write their outputs. The sets of a standard round, A, B, C, D and F, took 42 minutes together, and E, G and H 34 minutes. The writes of the options and the comparison take a few seconds per set. The profiler, which adds up the commit of all processes of a call, measured a peak of 32.1 GB for set A and at most 5.7 GB for each other set (B 1.1, C 1.0, D 3.5, E 5.7, F 5.4, G 3.7 and H 3.5 GB).

t409 took 2 hours and 26 minutes on OVSRV05 on 25 December 2026, in the same setting, for 3,423 Wijk areas as origins and as destinations in 101 origin blocks, with the chains from all stops (500 stop blocks): the source caches 381 s, the first call of `UpdateAll.cmd all -variant all` 8,167 s, the second call 123 s and the measurement 58 s. Of the first call the car cache took 4,457 s and the chains 1,668 s; each of the thirteen outputs took at most 3.7 minutes. The profiler, which adds up the commit of all processes of a call, measured a peak of 24.1 GB for the source caches (the street network) and 13.0 GB for the first call. The free memory of the machine, logged every five minutes, did not fall below 46 GB, but the street network took less than two minutes and fell between two of those measurements. The second call found all 31 outputs of the seven variants complete and calculated nothing.

## Source data

The folders are not in this repository. The test reads them from `NetworkModel` and `NetworkModel_priv` under `RegressionTestsAltSourceDataDir` of the machine, or from the folders that the environment variables `GEODMS_Overridable_NetworkModel_Dir` and `GEODMS_Overridable_NetworkModel_PrivDir` name. The first holds the timetable feed, the street network, the area boundaries and the other open sources. The second holds the licensed car speed profiles and must not be published. The folder `data/` of this project holds the small tables that the model reads from its own folder: the fare tables, a list of repairs of the bike share locations, and the classification of branches.

The MMD stores of the source data, among them the licensed speed profiles, have the form of GeoDMS 20.29, with the extension `.mmddata` on every data file (GeoDMS #1349), which an older build cannot read. Builds before 20.29 therefore read the copies `NetworkModel_pre2029` and `NetworkModel_priv_pre2029`, with the old file names. `batch/make_pre2029_data.py` makes them with hard links, so they take no extra disk space; run it again after every new copy of the source data. The config itself demands GeoDMS 20.28 or newer (`pareto_optimal_eps`), and an older build is reported as not run for t406 and t407. On 8 December 2026 20.28.0 gave all 109 values of both tests exactly, on the `_pre2029` copies.
