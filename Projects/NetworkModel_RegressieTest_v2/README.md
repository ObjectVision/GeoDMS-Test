# Network model regression tests (t406 and t407)

The configuration of a network model for accessibility, with the settings of a regression test. The model calculates, for every pair of an origin and a destination area and for every departure moment, the options by walking, cycling, car and public transport (chains of a leg to a stop, a ride on the timetable, and a leg from a stop), and merges the options of several components. The test runs the whole production flow for the Wijk areas of one province, so that the run takes less than an hour and a build of GeoDMS can be compared with a previous build step by step.

The test is part of a full run since its first green run on the test machine, OVSRV05, on 7 December 2026; its references in `batch/generic/references.json` come from that run. t407 is its small sibling: the same steps, settings and measurement with one departure moment (07:00) instead of four, in a project folder of its own (`NetworkModel_RegressieTest_v2_1moment`), with its own references. It needs source data that is not in this repository (see Source data).

## What differs from the model

This project is a copy of the `cfg` and `data` folders of the model, with these changes:

| File | Change |
| --- | --- |
| `cfg/main/ConfigSettings.dms` | Neutral default folders, and the settings `Test_Province` (default Utrecht), `Test_NrMoments` (default 4) and `Test_Id` (default t406, the test the measurement is for), which the environment variables `GEODMS_Overridable_Test_Province`, `GEODMS_Overridable_Test_NrMoments` and `GEODMS_Overridable_Test_Id` replace; batch/full.py sets 1 moment and t407 for t407. |
| `cfg/main/ModelParameters.dms` | Analysis moment Y2026, origin set and destination set `Wijk_enkele_Prov` with the province of `Test_Province`, the number of departure moments `NrDepartureMoments` (the first 1 to 4 of the minutes 0, 15, 30 and 45), and `PT_Chains_OriginStopsOnly` TRUE. |
| `cfg/main/SourceData/RegioIndelingen.dms` | The units `Wijk/Enkele_Prov` and `Wijk/Enkele_Prov_dest`: the Wijk areas of one province, as the Buurt areas have them. |
| `cfg/main/ModelParameters/Impl.dms` | The tag of the file names for a selection of one province, for the Wijk areas too. |
| `cfg/main/ExportSettings.dms` | The calls of git are removed. |
| `cfg/main.dms` and `cfg/main/RegressionTest.dms` | The container `t406_NetworkModel`: the pointer to the output folder of a step, and the measurement of the test. |
| `cfg/main.dms`, `cfg/main/NetworkSetup.dms`, `cfg/main/NetworkSetup/PublicTransport_Prep.dms`, `cfg/main/SourceData/GTFS/LoadFeeds.dms` and `cfg/main/SourceData/OSM.dms` | The status files that the model writes for its scripts in `batch/log` (the checks, the output folder and its blocks, the car caches, the chain blocks still to do and the caches of GTFS and OSM) go to `batch_log` in the project folder in LocalData, because the copy has no `batch` folder. |
| All files | Descr, comments and the texts of the fare tables leave out the references to the issues and pages of the repository of the model and the names of organisations; the `URL` property of the fare table that pointed there is removed. |

The scripts of `batch`, the documentation and the license file of the model are not part of this copy. Texts in the configuration that refer to those scripts have been left as they were.

`PT_Chains_OriginStopsOnly` limits the step that builds the public transport chains to the stops where a walking or cycling leg of the origins ends, in blocks of `MaxStopBlockSize` stops, instead of all stops of the timetable. It leaves a run for all origins of the country unchanged, because it is FALSE there.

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

`t406_8` writes `t406_8_NetworkModel_Results.result.json` (schema 2, kind `reference_comparison`) with these metrics: the number of origins, destinations, origin blocks, stops in the timetable, stops that the origins reach and stop blocks, and for each of the thirteen outputs the number of rows, of unique OD pairs and of unique OD pairs with a public transport chain, over all departure moments. The last two metrics of the size are the number of outputs without any OD pair and the number of outputs whose files hold another number of rows than their `od_tellingen.csv`; both are 0 when every component and every merge has counts and every file was read.

Next to the counts, the measurement reads the output files themselves (`PerBlock/tt_<moment>_<n>of<N>.parquet`), as t405 does: per output the number of rows (`count_tt`), the mean, shortest and longest travel time in minutes (`mean_tt`, `min_tt`, `max_tt`) and, for the outputs with a price column, the mean price in euro (`mean_price`). WW, CC and Car have no price column, because the merge computes their price. A component writes its times in whole seconds and a merge in minutes; the measurement converts both to minutes. The departure moments of an output are those in the header of its `od_tellingen.csv` (`alle` for WW and CC). The reference values were recorded from the checked run of 7 December 2026 on 20.31.0.m (epoch 20.29.0).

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

t407 (one departure moment) took 1,271 seconds (21.2 minutes) on OVSRV05 with GeoDMS 20.31.0.m on 8 December 2026, its first run: the sources 84 and 221 s, the legs 90 s, the chains 135 s, the car caches 490 s (about a quarter of those of t406), the six components 137 s together, the merges 58 s and their counts 44 s together, the measurement 12 s. The street network again commits the most, 22.8 GB. Walking and cycling do not depend on the departure moment and give the values of t406; public transport and car give about a quarter of the rows. Its references come from that run.

## Source data

The folders are not in this repository. The test reads them from `NetworkModel` and `NetworkModel_priv` under `RegressionTestsAltSourceDataDir` of the machine, or from the folders that the environment variables `GEODMS_Overridable_NetworkModel_Dir` and `GEODMS_Overridable_NetworkModel_PrivDir` name. The first holds the timetable feed, the street network, the area boundaries and the other open sources. The second holds the licensed car speed profiles and must not be published. The folder `data/` of this project holds the small tables that the model reads from its own folder: the fare tables, a list of repairs of the bike share locations, and the classification of branches.

The MMD stores of the source data, among them the licensed speed profiles, have the form of GeoDMS 20.29, with the extension `.mmddata` on every data file (GeoDMS #1349), which an older build cannot read. Builds before 20.29 therefore read the copies `NetworkModel_pre2029` and `NetworkModel_priv_pre2029`, with the old file names. `batch/make_pre2029_data.py` makes them with hard links, so they take no extra disk space; run it again after every new copy of the source data. The config itself demands GeoDMS 20.28 or newer (`pareto_optimal_eps`), and an older build is reported as not run for t406 and t407. On 8 December 2026 20.28.0 gave all 109 values of both tests exactly, on the `_pre2029` copies.
