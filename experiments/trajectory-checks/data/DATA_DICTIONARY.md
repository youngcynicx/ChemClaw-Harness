# Data dictionary

Each link opens one CSV file. Row counts exclude the header. The same physical application can occur in several comparisons. The rows do not form a single population. Read the [archive guide](README.md) for join keys, units and conventions.

## Archive and measurement

- [S01_runs](S01_runs.csv) · 31 rows. One archived v0.3.2 request. The 27 matrix requests have an r1–r3 suffix. Four named timing cases are additional requests. The original mean, maximum, span and age_range use the original anchor conventions.
- [S02_samples](S02_samples.csv) · 252 rows. One archived parent with the native anchor, start, nominal ready time, hard limit and withdrawal. Join by case and sample.
- [S03_replans](S03_replans.csv) · 12 rows. One recorded replacement in the archive. Prior paths and completed identifiers refer to the pre-change state.
- [S04_paired_samples](S04_paired_samples.csv) · 45 rows. One parent comparison. Deltas are comparison minus base in seconds.
- [S05_paired_frames](S05_paired_frames.csv) · 304 rows. One paired Grid path for the receiver timing comparison. Base and early frame digests refer to decoded arrays. same_file includes the envelope.
- [S06_targets](S06_targets.csv) · 252 rows. One nominal synthesis target and native age. Nominal zinc is in mM. The group is the synthesis group.
- [S07_pump_markers](S07_pump_markers.csv) · 504 rows. One pump marker recovered from the archived trajectory and event ledger. The local mark index is zero-based. A start uses pre_mark_s. A withdrawal uses mark_s.
- [S08_common_clock](S08_common_clock.csv) · 252 rows. One archived parent on the common pump clock. correction_s equals delay_s minus native_delay_s.

## Controller and clearance checks

- [S09_membership](S09_membership.csv) · 2,664 rows. One constructed membership fixture. actual_allow is the scheduler result. child_allow and global_allow are comparison rules.
- [S10_transactions](S10_transactions.csv) · 14 rows. One original transaction or scheduler test. after_event identifies the restored prefix. expected records the prescribed gate, observed the actual result.
- [S11_density](S11_density.csv) · 9 rows. One selected skill evaluated at a stated density factor. A factor of two halves the maximum increments.
- [S12_clearance](S12_clearance.csv) · 1,102 rows. One near parallel-axis observation at nominal density, with signed gap below 12 mm. Order by t_s before drawing a curve.

## Cold requests and recovery

- [S13_campaigns](S13_campaigns.csv) · 8 rows. One cold Split request. The limits refer to the working-solution group. A stopped request retains its incurred durations, with total_s empty.
- [S14_applied_paths](S14_applied_paths.csv) · 1,845 rows. One applied motion from S13 in chronological order. The final column flags reuse. The three digests refer to different representations.
- [S15_new_markers](S15_new_markers.csv) · 90 rows. One pump marker from S13. See S07 for timing conventions.
- [S16_new_clocks](S16_new_clocks.csv) · 45 rows. One complete parent timing observation from S13. See S08.
- [S17_recovery](S17_recovery.csv) · 2,832 rows. One recovery condition for a committed action, replayed from the preceding intent. Repeating recovery is part of the same fixture.

## Projected searches and transfer

- [S18_searches](S18_searches.csv) · 326 rows. One projected workload search, including the main pairs, extra rules, timing repetitions and six B2 controls. A key identifies the request.
- [S19_candidates](S19_candidates.csv) · 2,101 rows. One candidate entered by the search in S18, excluding warm repetitions. G_inc and A_inc count the current candidate. G, C and A accumulate over children.
- [S20_checks](S20_checks.csv) · 21,682 rows. One consumed verdict in S19. C is cumulative. position is local to the candidate. Repeated checks can share the receipt key.
- [S21_selected](S21_selected.csv) · 18,412 rows. One selected path in projected order. Prefixes can exist even if later children did not receive a plan.
- [S22_paired](S22_paired.csv) · 102 rows. One matched L/P comparison per initial partition and layout. The two outcomes read the same record at different call limits.
- [S23_transfer](S23_transfer.csv) · 16 rows. One projected Stöber group. The second group starts from the first projection. reached_at_360 refers to the preceding prefix.
- [S24_transfer_rejections](S24_transfer_rejections.csv) · 6 rows. One rejection in S23. G is the cumulative count within that group.

## Computation, checkpoints and geometry

- [S25_resources](S25_resources.csv) · 16 rows. One cold search with three audit workers. Positions are within a balanced block. planning_s ends at selection and total_s includes shutdown.
- [S26_checkpoints](S26_checkpoints.csv) · 84 rows. One combination of archived B2 state, check schedule and distance-screen setting. before, program and scene identify paired inputs.
- [S27_checkpoint_rejections](S27_checkpoint_rejections.csv) · 104 rows. One rejected placement for S26. A straight-line distance, where reported, is in meters.
- [S28_recheck](S28_recheck.csv) · 18 rows. One repeat of the transaction tests with the additional membership check or one stale duplicate attempt.
- [S29_cylinders](S29_cylinders.csv) · 15,792 rows. One parallel-axis cylinder observation for candidate 1 or 13 at one density. The two centers and cylinder dimensions are in mm. Ordinals are export order.
- [S30_original_searches](S30_original_searches.csv) · 6 rows. One replay of a Split search entered in the original B1 or B2 path. Cumulative totals include unsuccessful searches within the same request.
- [S31_archived_paths](S31_archived_paths.csv) · 9,690 rows. One archived applied trajectory with compressed digest and event link. Paths are source identifiers. Raw files are outside the numerical archive.
- [S32_axial_sensitivity](S32_axial_sensitivity.csv) · 36 rows. One imposed change to the sum of axial half-lengths with the recorded positions fixed. Minimum taken over the entire retained sample set.

## Complete executions and readbacks

- [S33_integrated](S33_integrated.csv) · 12 rows. One complete B2 request with native replacement. G_total and C_total include all initial and replacement searches.
- [S34_integrated_paths](S34_integrated_paths.csv) · 3,624 rows. One applied motion in S33. Fields parallel S14.
- [S35_markers](S35_markers.csv) · 216 rows. One pump marker from S33. See S07.
- [S36_delay](S36_delay.csv) · 108 rows. One parent timing from S33. See S08.
- [S37_search_ledger](S37_search_ledger.csv) · 94 rows. One actual search in S33. event locates the preceding planning state. G and C restart here.
- [S38_motion_prefix](S38_motion_prefix.csv) · 21 rows. One labeled-prefix comparison. equal_clocks_in_prefix counts matched entries inside the shared prefix. See S51 for the uninterrupted clock prefix.
- [S39_original_controls](S39_original_controls.csv) · 915 rows. One applied motion from the three archived B2 controls. These are subsets of S31 with decoded-frame and preflight digests.
- [S40_applied_reaudit](S40_applied_reaudit.csv) · 377 rows. One fresh finer-density evaluation per applied path in the intact Split B1 request using P. The matched longer L run adds no new path.

## Proposal order and check schedules

- [S41_placements](S41_placements.csv) · 88 rows. One of the 44 retained Split proposals supplied in isolation under L or P. Candidate numbers always refer to the original list.
- [S42_order_controls](S42_order_controls.csv) · 8 rows. One of eight direct searches with a reordered list. accepted_candidate is an original identifier and C is the number of positions entered.
- [S43_order_counts](S43_order_counts.csv) · 36 rows. One exact permutation count for a given list, schedule and pair of limits. Integer fields must be read at full precision.
- [S44_docks](S44_docks.csv) · 272 rows. One initial dock, including availability, occupancy and whether the occupant is required. Empty module means no initial occupant.
- [S45_cadence](S45_cadence.csv) · 4,692 rows. One reconstructed combination of layout and check schedule for intact B1. Prefix digests come from the accepted projection.
- [S46_cadence_controls](S46_cadence_controls.csv) · 6 rows. One of six direct control searches at interval four. Compare by layout and rule to S45.

## Opening tests and the effects on samples

- [S47_openings](S47_openings.csv) · 8 rows. One first-opening check on a nominally passing item from S41. The minimum here uses the parallel-axis observation subset.
- [S48_opening_geometry](S48_opening_geometry.csv) · 26,868 rows. One parallel-axis sample underlying S47. The dimensions, coordinates and times follow S29.
- [S49_grid_actions](S49_grid_actions.csv) · 184 rows. One applied action of the last Grid characterization group. Absolute campaign times are in seconds. origin_s defines the common group entry.
- [S50_parent_changes](S50_parent_changes.csv) · 81 rows. One parent compared with L0 on the same layout. All differences are alternative minus reference.
- [S51_prefix_definitions](S51_prefix_definitions.csv) · 9 rows. One comparison of new B2 runs at successively different matching criteria. A prefix always stops at the first disagreement under its own criterion.
- [S52_positive_test](S52_positive_test.csv) · 4 rows. One additional bound evaluation at a specified density. Each test corresponds to an opening that passed the original check.
- [S53_support_points](S53_support_points.csv) · 79,070 rows. One pose in S52, including nonparallel poses. dx_mm through dz_mm describe the center displacement, a and b the two unit axes.

## Additional request and compilation records

- [S54_positive_campaign](S54_positive_campaign.csv) · One row. One corrected request with the extra W32/W64 condition. This record has its own case label.
- [S55_positive_paths](S55_positive_paths.csv) · 377 rows. One applied motion in S54. Fields parallel S14.
- [S56_positive_markers](S56_positive_markers.csv) · 18 rows. One pump marker from S54. See S07.
- [S57_positive_clocks](S57_positive_clocks.csv) · 9 rows. One parent timing from S54. See S08.
- [S58_technical](S58_technical.csv) · One row. One technical interruption before motion, excluded from all outcome counts. Retained error and source digests document the correction.
- [S59_groups](S59_groups.csv) · 515 rows. One group in the final program of each of the 52 requests in S01, S13, S33 and S54. S82, S92 and S97 hold separate follow-ups. Committed counts and full compiled counts are separate.

## Check positions and new geometries

- [S60_perturbations](S60_perturbations.csv) · 9 rows. One reference or modified geometry. Coordinates give the compiled bodies and motion targets in the tabletop frame.
- [S61_slot_searches](S61_slot_searches.csv) · 40 rows. One direct search after displacement by one slot. The five schedules were run from the same initial state for each geometry.
- [S62_slot_candidates](S62_slot_candidates.csv) · 580 rows. One candidate in S61. block_sizes lists the sizes actually offered to the sequential reader, in order.
- [S63_slot_calls](S63_slot_calls.csv) · 11,042 rows. One attempted generation in S62. A missing n_frames indicates failed generation. A blank passed denotes an unconsumed verdict.
- [S64_position_frontier](S64_position_frontier.csv) · 134 rows. One exact search optimum for a maximum block allowance on the stated traces. positions excludes the implicit final boundary.
- [S65_reconstructed](S65_reconstructed.csv) · 34 rows. One reconstruction with positions fixed from the original Split trace. gap_G is S minus E.

## Extended searches and density checks

- [S66_extensions](S66_extensions.csv) · 2 rows. One E search beyond the original 16 positions in a geometry with no accepted placement among those positions.
- [S67_extension_items](S67_extension_items.csv) · 88 rows. One entered candidate for S66. Includes the first reported pair for a failed contact check, if available.
- [S68_extension_calls](S68_extension_calls.csv) · 135 rows. One attempted generation in S67. Same schema as S63.
- [S69_density_results](S69_density_results.csv) · 1,331 rows. One additional finer-density evaluation per distinct combination of scene and decoded frames across five requests.
- [S70_density_links](S70_density_links.csv) · 1,595 rows. One application linked to S69 by evaluation_key. Equal frame content can be shared across separately labeled steps.

## Remembering a rejected relocation prefix

- [S71_prefix_memory](S71_prefix_memory.csv) · 136 rows. One reconstructed first-solution search with within-request memory of rejected relocation prefixes.
- [S72_direct_prefix](S72_direct_prefix.csv) · 52 rows. One candidate in each of four direct searches on Split with the same memory rule.

## Three-worker repeat searches

- [S73_repeated_searches](S73_repeated_searches.csv) · 16 rows. One three-worker search on Split initialized with the exact receipts consumed in the corresponding S25 search. Match on block, position and gate.

## Matched work, different block counts

- [S74_equal_checks](S74_equal_checks.csv) · 8 rows. One three-worker search on the original Split layout for a paired comparison between the eager rule and the fixed positions 1, 2 and 3. Match on block.

## The first group of three programs on a shared workcell

- [S75_handoff_searches](S75_handoff_searches.csv) · 12 rows. One projection at the first group of a program in the archived v0.4.1 sequence. Stage 1 starts with the original bench. Stages 2 and 3 start after a handoff. Reference fields are the archived decision at that entry.
- [S76_handoff_reference](S76_handoff_reference.csv) · 127 rows. One recorded application from the three original first groups, with file, readback and preflight fingerprints. The field verified_fk counts poses with rechecked kinematics and tip_tcp counts additional pipette tip readbacks.
- [S77_handoff_calls](S77_handoff_calls.csv) · 508 rows. One call to generate motion during a projection in S75. Join by stage and rule, then match by index to S76. The block index counts nonempty requests starting at one. All four projections read the same original group entry.

## Checking up to the first opening on two new sets of rack positions

- [S78_required_racks](S78_required_racks.csv) · 9 rows. One coordinate check per starting layout. Compare D0 with M01 and D4 with M03 at their targets and in the MuJoCo model. The original Split row is a coordinate reference.
- [S79_opening_searches](S79_opening_searches.csv) · 40 rows. One direct three-vial projection for each of five checks on each of the eight changed starting positions specified in S78. The field extra_positions describes boundaries in addition to the candidate end. Here m counts relocations.
- [S80_opening_candidates](S80_opening_candidates.csv) · 565 rows. One candidate visited within an S79 search. Join on key. Blocks are ordered requests for one or more trajectory checks. Consecutive block sizes are separated by spaces.
- [S81_opening_calls](S81_opening_calls.csv) · 4,314 rows. One generation attempt per motion across S80. Join on key and C. An empty fingerprint denotes a failed generation attempt. Empty verdict fields identify motions with no consumed independent check. The running index G spans candidate boundaries.

## Cold requests in one layout where the smaller group used more calls

- [S82_partition_requests](S82_partition_requests.csv) · 4 rows. One additional B1 request for perm_3120. Same conventions as S13. The first group records exclude relocations. Operation 27 and its vial are empty if absent.
- [S83_partition_paths](S83_partition_paths.csv) · 1,133 rows. One applied motion for an S82 request. Same conventions as S14, including trajectory fingerprints. A request that stops before moving contributes no rows.
- [S84_partition_markers](S84_partition_markers.csv) · 54 rows. One pump marker for a completed S82 request. As in S15, join on case, sample and marker type.
- [S85_partition_clocks](S85_partition_clocks.csv) · 27 rows. One parent clock for a completed S82 request. Same interval and signed delay as S16.
- [S86_partition_events](S86_partition_events.csv) · 35 rows. One candidate observed in the S82 working groups. C and G accumulate across groups. The runtime identifies a budget interruption without returning a verdict or final layout. S19 gives the corresponding extended searches.

## The gap between moving cylinders under joint interpolation

- [S87_opening_intervals](S87_opening_intervals.csv) · 1,514 rows. One interval of recorded frames from the first W32 opening, including stationary intervals. The fixed cap centre is the origin. dq1_rad to dq7_rad are changes of the seven hinge coordinates. Each axis and pivot is a space-separated triple at the start of a moving interval. Axes are unit vectors. Pivots are in mm. Link lengths, tool offset, local centre offset and farthest distance from the centre bound the chain. max_support_error_mm compares the extracted support data in S53 to fresh forward kinematics.
- [S88_interval_bounds](S88_interval_bounds.csv) · 6 rows. One bound on the minimum distance over an entire model opening for this pair. Densities 0, 1 and 2 use raw frames, nominal and finer samples to subdivide the same interpolation, respectively. not_positive counts intervals unresolved for a positive gap. below_0p1 counts those with a lower bound below 0.10 mm. Critical frame and witness indices are zero-based. The error terms, lower and upper bounds and chord deviations use mm.

## Full candidate lists after the three new stock-rack refusals

- [S89_longer_searches](S89_longer_searches.csv) · 15 rows. One post hoc search per rule and unresolved D0 displacement in S79, up to 44 proposals or the first accepted plan. fits_360_full_list applies a 360-call allowance to the extended record with the candidate limit lifted.
- [S90_longer_candidates](S90_longer_candidates.csv) · 495 rows. One candidate per S89 search. The first 16 items match S80 within each layout and rule, apart from cache state and recording label.
- [S91_longer_calls](S91_longer_calls.csv) · 3,852 rows. One generation call per S89 search. As in S81, blank verdict fields indicate no consumed independent verdict. The first 16 proposals match S81 apart from cache state and recording label.

## Two fresh requests differing in the number of placements allowed

- [S92_capacity_requests](S92_capacity_requests.csv) · 2 rows. One cold B1 request after displacing the D0 stock rack 30 mm in the negative x direction. The 360-call allowance is the same for limits of 16 and 44 candidates. This is a selected example.
- [S93_capacity_paths](S93_capacity_paths.csv) · 379 rows. One applied trajectory for an S92 request. Working paths can be checked step by step against S91 by step identifier, number of frames, duration and preflight fingerprint.
- [S94_capacity_markers](S94_capacity_markers.csv) · 18 rows. One pump marker in an S92 request that completed, linked to S93 by case, event and trajectory hash.
- [S95_capacity_clocks](S95_capacity_clocks.csv) · 9 rows. One parent clock in a completed S92 request. This uses the timing convention of S16 and joins to S94 by case and sample.
- [S96_capacity_events](S96_capacity_events.csv) · 49 rows. One observed working-group candidate from S92. The first 16 all have verdicts. The stop after the last rejection in the limited request does not count as an attempt on placement 17.

## Late checking with the same added separation requirement as S54

- [S97_late_separation](S97_late_separation.csv) · One row. One late-check request on the same initial layout, with the same extra separation criterion as S54. The summary also records digests over the ordered marker and sample values, with column selection given in gap_verify.py.
- [S98_separation_paths](S98_separation_paths.csv) · 377 rows. One applied motion from S97. Entries with a pump anchor include the time immediately before the stroke, the end of the stroke and the reconstructed marker. Match with S55 by index, and with S56 by sample and anchor.
- [S99_separation_attempts](S99_separation_attempts.csv) · 30 rows. One observed proposal under the positive-separation test, for either S54 or S97. A nonempty pair_trace means that the ordinary trajectory verdict for that opening passed and the extra bound was computed. The opening_verified flag records a subsequent success event, after both checks. Earlier ordinary failures leave the additional fields blank.

## Elapsed time for the last Grid planning decision

- [S100_final_search_times](S100_final_search_times.csv) · 40 rows. One timed group search for the last Grid root under L0 or P0, in an empty-at-entry branch or one primed with the verdicts used by that branch. Use case, group and source_event to join S37. P0 used the L0 root input after verifying equal task state. inputs hashes the actual input, reference_inputs hashes the original S37 input. A counts consumed checks, computed counts new evaluations and lookups includes all offered motions. n_rejected counts completed rejections. The selected digest covers the step, trajectory and duration list, while checks_sha256 covers consumed step, trajectory and verdict triples. elapsed_ns and cpu_ns are interval lengths in nanoseconds. Divide by 10^9 for seconds. Timestamps locate the measurement and are not used for subtraction. The cache field distinguishes empty, primed with all verdicts, and passes retained by the original checker. See grid_trace.txt for the sequences and README.md for its schema. Method and crossing calculations are in grid_timer.py and grid_wait.py.
