# LandUseModelling v2026.12 regression test (t612)

This project is LandUseModelling, the Land Use Scanner student edition (ObjectVision/LandUseModelling), at tag v2026.12: commit 4505912 on main, 9 December 2026. GeoDMS-Test runs it as t612, next to t611 (the demo of January 2023, Projects/lus_demo_2023) until t611 is retired.

In the release every weight of the suitability maps is 0.0 except those of the current land use, so that students fill them in themselves. Its five scenarios therefore have the same suitability and differ only in their claims; A1_GE_Policy is a copy of A1_GE, claims included. The test fills in two scenarios, so that each exercises another part of the model, and allocates both with the two methods of the model: the discrete allocation (discrete_alloc_sp) and the continuous one (a logit model whose balancing factors are fitted to the claims by iterative proportional fitting, 200 iterations). Plausible results are not the goal.

## What the test changes against v2026.12

| file | change | why |
|---|---|---|
| cfg/demo/ScenarioComponents/A1.dms | the 126 lines of the thematic maps (accessibility, noise, landscape, altitude, soil, safety) and of the distance decay of land use get a weight of 1.0 to 5.0, in turn, in each of the six land-use types | A1_GE reads the thematic maps and computes the distance decay |
| cfg/demo/ScenarioComponents/B2.dms | the 63 lines of the policy maps (spatial plans, Natura 2000, NNN, room for rivers, groundwater, reservations for infrastructure) get a weight of 5.0, those of the distance decay of the policy maps 3.0 | B2_RC reads the policy maps; their penalties make suitabilities negative |
| cfg/demo/Templates/Allocation_Procedures.dms | the threshold of discrete_alloc_sp is -1000000 instead of 0 | the discrete allocation leaves out every cell whose suitabilities are all below the threshold; with the penalties of B2_RC that is so much land that the minimum claims cannot be met, and the IntegrityCheck on statusFlag stops the run |
| cfg/demo.dms | IntegrityCheck GeoDMSVersion() >= 17.0 instead of 16.0; ConfigSettings included; the container t612_LandUseModelling_results_test with the measurement and RecordReferences | GeoDMS 16.0.5 cannot read two of the tifs of the data ("Uknown tiff pixel value type"), so an older build is reported as not run |
| cfg/demo/ConfigSettings.dms | Overridable/LUSDemo2026_DataDir, default %SourceDataDir%/LUS_Demo_v2026.12 | batch/full.py overrides it per machine (GEODMS_Overridable_LUSDemo2026_DataDir) |
| all files that read data | %ProjDir%/data is %LUSDemo2026_DataDir% | the data lives in the regression source data, not in the project folder |

## The measurement

t612_LandUseModelling_results_test/result_json compares four maps on the 100 m grid cell by cell with TestReferenceFiles/t612: A1_GE and B2_RC, each discrete and continuous (the predominant land use). A cell that differs counts; the report wants 0 differing cells per map.

The references were recorded with GeoDMS 20.31.0.m on OVSRV05 on 9 December 2026, by running t612_LandUseModelling_results_test/RecordReferences, which writes the four maps to %LocalDataDir%/Regression/t612_references; the tifs and tfws were copied to TestReferenceFiles/t612. The four maps took 39 s together (discrete 8 and 3 s, continuous 12 s each).

## How the model behaves with other weights

Students fill in the weights themselves, and some choices are known to make the model fail. On 9 December 2026 the weights of the test were varied with GeoDMS 20.31.0.m (not part of the test):

| weights | discrete | continuous |
|---|---|---|
| all ×100 (current land use 2000 instead of 20) | 212 of 9.1 million cells differ from t612: the discrete allocation depends on the order of the suitabilities, not on their size | breaks down without an error or a warning: nature, agriculture and building lots disappear, residential grows from 0.37 to 2.1 million cells; exp(beta × suitability) exceeds the range of float32 |
| all ×0.001 | 213,000 cells differ: the suitabilities are rounded to int32 | every endogenous cell becomes agriculture, the largest claim: with suitabilities near 0 the logit gives every type the same chance |
| penalties of B2_RC ×100, threshold -1000000 | runs | runs |
| penalties of B2_RC, threshold 0 as in v2026.12 | stops: IntegrityCheck on statusFlag, too little land above the threshold for the minimum claims | runs |

GeoDMS itself did not crash in any of these runs.

## Source data

The data is lus_demo/data of the tag (87 files, 82 MB), copied unchanged to RegressionTestsSourceDataDir/LUS_Demo_v2026.12. Copy it to that folder on every machine that runs the suite, and the references to TestReferenceFiles/t612.
