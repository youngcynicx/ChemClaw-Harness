# Numerical data and verification scripts

**When Early Trajectory Checks Keep a Batch Intact in a Simulated Dual-Arm Laboratory**

This archive accompanies the article and its Supplementary Methods. It contains observations from deterministic simulations, replayed archival observations, controller test fixtures and numerical reconstructions. All numerical checks use Python 3.10 or later and its standard library. The optional timing driver grid_timer.py requires the prepared simulator and integrated records described in Simulation_Scripts.zip. It is never invoked by the numerical checks. There is no hardware, network, account or package-installation step.

## Start with a reproduction check

Extract the archive into an empty directory. Open a terminal in that directory. Use python3 if that is the name of the Python 3 interpreter on the machine.

```text
python -B verify_files.py
python -B recompute.py
python -B budget.py --calls 360 --candidates 16 --width 3 --list
python -B budget.py --calls 100 --candidates 13 --layout split
python -B pauses.py --pair 20 --last 0 --intact 0
```

Verification requires Python assertions. Do not pass -O or -OO. The first command checks the distributed files against the enclosed SHA-256 manifest. The second runs numerical and internal-consistency checks. It ends with “All supplied numerical checks passed.” All five commands are read-only. No existing results need to be overwritten.

For a quick check, the 34 intact-group inputs at 360 calls and 16 candidate slots give 18 complete projected plans with L and 34 each with R, P and E. On the original Split input the corresponding full costs are 813, 309, 105 and 91 calls. At 100 calls the E plan fits and the P plan does not. The latter calculation reads the same deterministic attempts at a smaller allowance.

The last command illustrates a clock sensitivity calculation for the final Grid group. It adds 20 s before the first child in the divided case. The example is hypothetical. Try other nonnegative pauses in seconds. It fixes the common history through application 255, all movement durations, the number of searches and the withdrawal order. There is no explicit advance of the campaign clock between those remaining motions. A value for one pause does not predict the others. It does not convert measured host latency to a physical withdrawal time.

A separate comparison times the searches at the last grouping decision. Run `python -B grid_wait.py` for the effect of charging all measured elapsed search time as an additional wait, `python -B grid_wait.py --fraction 0` for the simulator clock or `python -B grid_wait.py --fraction 0.5 --process` for a half-charge sensitivity using process time. The S100 rows measure real host computations on a shared computer. The resulting changes in withdrawal times are calculated under the fixed-motion assumption. No time is charged before the common entry to the final group. Ties are calculated from the unrounded values. A negative difference means earlier under P0. Neither source of timing data measures the response of a physical robot.

The companion [grid_trace.txt](grid_trace.txt) gives one JSON object per S100 row, in row order. Each object identifies the pair, case and group. The lookups array contains [trajectory fingerprint, hit] for all offers, including those never consumed. The checks array contains [step, trajectory fingerprint, verdict, hit] for each consumed result. A hit is 1 for an existing record and 0 otherwise. The computed array lists newly evaluated results. Each rejected element gives the candidate rank, step, cumulative calls and recorded reason for a completed rejection. The selected motions are already in S34. The script grid_wait.py checks these arrays against the counts and digests in S100 and the applied paths in S34. The extraction omits the simulator scenes, full evaluation objects and absolute paths.

The empty condition starts each branch with no files, the primed condition preloads both passing and failed verdicts and the passes condition reuses only the files actually retained by the serial evaluator. We added the passes condition after seeing that the same failure recurred but was absent from the original store. Find it by comparing the failed trajectory fingerprints across the two branches. No condition shares a verdict store between L0 and P0.

## What a smaller group saved

Try `python -B partition_costs.py --layout perm_2031` and `python -B partition_costs.py --layout split`. The script matches each smaller partition against the intact working group under the same rule and checks the rack sequences, rejections by child and the counts of selected motions. On perm_2031 with L and singletons, the extra selected work was six calls and the saving on rejected candidates was 190. The net change was −184. Original Split saved 420 calls on rejection but its overall cost with singletons still exceeded 360. Use --csv to print all four comparisons for each of the 34 inputs. A smaller grouping changes the instructions even if it selects the same rack positions.

## Choosing the positions for early checks

The command below finds one common set of extra check positions for all candidates in a record. The final boundary is implicit. The upper bound applies to blocks per candidate. The three reported sums are generation calls G, ordered results consumed A and nonempty blocks actually requested, in that order of priority. For the remaining ties the algorithm prefers fewer extra positions, then the earlier list in lexicographic order. “Offered” counts generated trajectories passed to the check routine. It can exceed A when a block fails.

```text
python -B choose_checks.py --cohort split --blocks 2
python -B choose_checks.py --cohort all34 --positions 1 2 3
```

The first command selects position 3, giving 102 calls, 91 results consumed and 14 blocks across 13 candidates. The second scores the specified positions over 228 candidates, giving 2672 calls and 546 blocks. Omitting both rule options gives the smallest set attaining the eager generation count. To score L use --positions followed by no numbers. A position at or beyond a candidate’s last motion has no additional effect.

For a change of geometry try `python -B choose_checks.py --cohort d2_xm30 --positions 1 2 3`. This scores the original Split positions on the occupied dock displaced by −30 mm along x. It gives 223 calls with two first failures at position 4. Adding position 4 reduces the count to 99. That new set is fitted with knowledge of the test outcome. The other seven configurations in S61 can be selected by layout name. Each calculation ends at acceptance or after the first 16 proposals. On the two unsuccessful configurations, smaller counts still describe a failed search.

The script can also work with a new CSV. For a small synthetic example, save the following four rows and header as trials.csv outside the extracted directory.

```csv
length,failed_generation,failed_check
6,,2
6,5,3
7,0,
6,,
```

Then run `python -B choose_checks.py --csv ../trials.csv --blocks 2 --json`, adjusting the relative path if necessary. It should return position 3 and 12 calls. Eager checking would use 11 calls. The third row costs no calls.

One row represents one attempted candidate. Use the intended number of motions, including relocations and excluding archive-only actions. Indices start at one. The second column is the first generation failure in a late replay. Use 0 only for a candidate screened out before generation. The third is the first failed check in an eager replay. Write an empty field for a failure that did not occur. The second row can reach a generation failure under L and an earlier failed check under E. Truncation at a budget or missing observations must not be coded as a pass. Pair replays only if they generated the same shared prefix from the same state and used the same evaluator. Include each attempted candidate once, with no invented attempts after acceptance.

These are within-record calculations for a fixed order, with no change in the next candidate after rejection. They do not optimize latency or estimate the outcomes of a changed workcell. Use different records for choosing and evaluating a rule if the question is transfer. The dynamic program enumerates the integer positions up to the largest candidate length. For the supplied data this is at most 67.

## Which files address a particular question?

|Question|Where to start|What is compared|
|---|---|---|
|Why did the archived request stop?|S01, S03, S30, S31|Application history and individual searches, including unsuccessful ones|
|What changed when the checks moved?|S18–S22, S44–S46|Paired projections, individual candidates and the exact ordered verdicts read|
|Could a different order have worked?|S41–S43|44 isolated placements, eight actual reordered searches and exact permutation counts|
|What if the check positions are fixed in advance?|S60–S68|A fixed set from Split, exact within-record optimization and eight new geometry settings|
|What reached the execution simulator?|S13–S16, S33–S39, S49–S51, S54–S59|Path digests, transactions, final compiled groups and pump times|
|Do checks aligned with the first operation save calls on additional inputs?|S78–S81|Direct comparisons after moving the starting position of either rack required for the first group|
|What if repeated failed moves are remembered?|S71 and S72|Reconstruction for 136 searches with four direct checks of the complete candidate sequence on Split|
|What did the second task show?|S23, S24|Two projected groups in four layouts on a separate release|
|Does the result carry over to the first group after another program?|S75–S77|Three archived first groups in a shared workcell, including the two program transitions, and four projections per group|
|What does a shorter call count cost?|S18, S20, S25, S73, S74|Sequential logical work, reused checks, concurrent work and host times|
|Can a smaller group require more search?|S18–S22, S82–S86|Matched partitions and four additional applications on a layout selected after the reversal was observed|
|What lies beyond the first 16 candidates on the new layouts?|S89–S91|Extension of the three unsuccessful D0 searches with all five rules|
|Does changing the number of candidates alone change execution?|S92–S96|Two cold requests on the negative x displacement of D0 with a fixed allowance of 360 generation calls|
|Can waiting for a decision change which sample is later?|S34, S36, S37, S49, S50, S100|Combine the refusal and first-child planning times before S07 and S08. Include the last child before S09 only. The P0 times enter before all three draws.|
|Do the two rules still give matching movements when an additional condition changes the plan?|S52–S58, S97–S99|Compare both requests with the same added separation requirement on the first opening|
|What can happen between samples?|S52–S53 and S87–S88|Bound the minimum separation between two specified cylinders along the evaluator’s joint interpolation|
|How sensitive was the geometry?|S11, S12, S29, S32, S40, S47, S48, S52, S53, S69, S70|Sampling density, two cylinder proxies and an additional condition for one opening|
|When can the scheduler change the group?|S09, S10, S17, S28|Constructed set tests, restored states and action receipts|
|How were sampling delays calculated?|S02, S04–S08, S15, S16, S35, S36, S49–S51, S56, S57|Native anchors, common pump anchors, absolute delays and paired changes|

Open [the data dictionary](DATA_DICTIONARY.md) for a description of the unit of every file, its row count and a direct link. The machine-readable [file index](file_index.csv) adds the field list and file hash. CSV numbers S01–S100 differ from the table and section numbers in Supplementary Methods.

In S71, skip_rank_source_length contains a space-separated list of three integers per omission, separated by slashes. The first integer is the rank removed, the second is the earlier observed rejection and the third is the length of that failed relocation prefix. For example, 9/2/2 removes rank 9 on the evidence of the first two moves of rank 2. C continues to count that proposal. The field non_relocation_calls removes even the cost of the remaining relocation calls to provide an optimistic accounting bound. In S72, “prefix” denotes an actual omission in a new planner run. Those four runs start with an empty store for L and allow only exact receipt reuse within that experiment. The rejection memory itself resets for every search.

## Reading the records

- All CSVs have a header, a comma delimiter and UTF-8 encoding. Some have a byte-order mark. Open with utf-8-sig and newline="" in Python. Import IDs, SHA-256 digests, dock strings and exact permutation counts as text in spreadsheet software. In particular, a placement such as 03126 starts with zero, and 44! is far beyond standard floating-point precision.
- A blank field indicates a quantity unavailable or inapplicable for that row. The number 0 is a measured count or a false indicator. Boolean fields use 0/1 or False/True. A budget interruption is retained. A request stopped after movement has no completed-campaign time, even if its incurred motion time is known.
- Times are seconds unless stated otherwise. Host computing time and both simulated clocks use separate fields. Volumes are nominal µL. Subscripts mm and m distinguish millimeters and meters. Angles are degrees unless specified. Reported differences are computed at stored precision before rounding.
- The principal data use ChemClaw Harness v0.3.2. S23–S24 use v0.4.1 in its return-home mode. S75–S77 use separate v0.4.1 records from the continuous long-tip sequence. A parent S01–S09 and its corresponding receiver C01–C09 are different vessels. S01 as a sample ID has no relation to file S01. Original case and run_id identify an execution, seq identifies an event within it and index counts applicable paths. A protocol step can keep its motion after a name change.
- B0 is the serial policy. B1 uses a fixed program and dedicated tips. B2 permits regrouping and compatible reuse. The internal planner tag alone does not identify a policy. The original batch root is the complete work of one first-level group. Child groups retain its scope.
- L checks after generating the candidate. R first checks the relocation block. P first checks through the first protocol operation, including all relocations. E checks every motion. S checks after motions 1, 2 and 3 and at the end. Fk checks once at position k and at the end. Qk checks every k motions and at the end. The last required boundary is always present, with no empty trailing block. D is an additional loaded-vessel screen for B2. The suffix 0 means D is off and 1 means D is on.
- G counts calls to generate a nonarchive skill, including a failed call. C counts proposals entered. A counts ordered checks consumed, even on a cache hit. A block is one nonempty request for checks. In S25, S73 and S74, block is the experimental order block. offered can exceed A. A job sent to a worker can be canceled or complete without its result being needed.
- S25 and S73 use the same timing boundary. The pool has three worker slots. Cached offers can bypass the pool. In S73, initial_cache is the number of distinct consumed receipts copied before the clock starts. All logical checks hit. Computed jobs are consequently speculative. receipt_inventory_sha256 identifies the map from cache keys to the SHA-256 digests of those seeded files. The two sets were run in different periods on a shared host. Serial timings in S18 also include compilation and initialization.
- S74 contains a separate paired timing experiment. Both rules used three worker slots and started with empty stores. Check order and trajectory identities are independently compared with the original Split E entries in S20. The field blocks counts nonempty calls to the evaluation routine. block_sizes and block_times_s list the corresponding counts and times in order, separated by spaces. The time check_region_s includes cache access, worker tasks, waiting and brief handling of yielded results by the caller. It is a subset of the time to selection. The field other_s is the remainder. The paired difference in each block is E minus S. Intervals between measurements and all local setup time are outside the comparison.
- For a geometric replay without robot meshes, run `python -B interval_bounds.py`. The script uses angular increments and lines of rotation relative to the fixed W64 cap, as observed at the start of each frame in the two applied W32 openings. It recomputes the positions in S53 using Rodrigues rotations, bounds the motion between those positions and reproduces S88. The only geometry covered is this pair of finite cylindrical proxies. The computation uses floating point with a numerical allowance. No physical tolerance or claim for the entire workcell follows.
- S82–S86 follow up one of the two assignments where the 2 + 1 partition cost more than 360 and the intact group fit. S82 and S86 include the interruption. The interrupted request contributed no paths or clocks to S83–S85. These are four applications on a previously tested layout. S59 is the earlier compilation inventory for 52 requests, frozen separately.
- S78–S81 concern a separate test of the two required racks. With m relocations, H checks each of the first m + 1 motions separately and then the remainder together. S4 checks each of the first four motions separately and then the remainder together. The E, P and S rules are unchanged. This study contains no late trace. Its files identify the outcomes of the five observed schedules, without filling in any unobserved continuation. Use opening_check.py to inspect the paired evidence. It also reconstructs H and S4 on the earlier 34 and eight inputs for which L records exist.
- In S75–S77 the rule field has L, P, E or S. Stage identifies the program, with two changes of program within a single simulated campaign. The acquisition order was stage 2, then 3, then 1. All four plans within each stage start at the same saved state. The actual projected calls used a serial evaluator with an exact-match store shared within this experiment. The first row in file order need not be the earliest measurement. No time comparison is intended. The recorded arrays can have both tcp_readback and pipette_working_tcp_readback. Their kinematics were checked against the model before removing these execution-only observations to reconstruct the preflight digest. The digest of the full array retains both fields when present.
- Key joins for projected searches are key, then C, then position within the candidate. A C value on a cumulative workload spans all its children. A rank in S41 identifies a proposal in the reference list. A C value in S42 is the number entered in a particular ordering. Distinct proposals may share an identical first motion.
- S18 series main and alt are the principal B1 searches and extra check schedules. warm1–warm4 are separate timed repetitions. Series reset covers three separately initialized B2 partitions at 360/16. Series fixed retains the B2 group at 1080/48. Series strict uses the original numerical limits and a fixed intact group with P or E. Search counters in S30 and S37 concern attempts made during one campaign.
- For comparisons with the original clock fields of B0, use S08. The common delay is withdrawal completion minus first zinc dispense onset minus 1800 seconds. The archived span in S01 is the largest withdrawal span within a synthesis group. The age range is the maximum minus the minimum parent age over all nine parents. The two have different denominators and time anchors.
- A preflight digest covers the timed motion and metadata before application. A frames digest covers the full decoded ordered frame array, including application readbacks. The compressed digest covers the original file and its run-specific envelope. Matching paths and matching application times are tested separately. A digest can compare supplied objects but cannot recreate the originals.

## Individual checks

|Script|Purpose|
|---|---|
|budget.py|Read a smaller G or C limit and inspect candidate termination on a named layout|
|cadence_replay.py|Enumerate placements from S44 and reconstruct each check schedule from L and E inputs|
|partition_costs.py|Separate the extra selected work from savings on rejected proposals for each smaller partition|
|choose_checks.py|Fit or score fixed check positions on the distributed data or on a separate paired record|
|position_fit.py|Solve the fixed-index problem for each block allowance and check short cases by enumeration|
|prefix_memory.py|Reconstruct which ordered attempts a remembered relocation failure would remove, then compare with four actual searches|
|grid_wait.py|Verify final search inputs and selected lists against S34 and S37. Calculate wait fractions and conditional changes under wall or process time|
|grid_timer.py|Optional simulation driver requiring the integrated study. Invoked only in the waiting stage, never by recompute.py|
|pauses.py|Check every shifted Split event time in the retained records and recalculate the hypothetical Grid pauses|
|slot_check.py|Check the new geometry inputs, generated prefixes, five direct rules and longer lists|
|order_count.py|Count exact successful orderings using integers and compare with small direct enumerations|
|geometry.py|Recompute the parallel-axis gap and imposed half-length sensitivity|
|support.py|Evaluate projected cylinder separation, selected openings and the complete S40 readback linkage|
|gap_verify.py|Reconcile both planning traces, applied motion fingerprints and pump markers when both L and P use the added separation requirement|
|capacity_check.py|Match the two new applications against S79–S81 and S89–S91, including all initial attempts and the executed working trajectories|
|longer_check.py|Match S89–S91 to the original candidate order, the S79–S81 prefix and the observed calls under every schedule|
|interval_bounds.py|Reconstruct relative kinematics with no external library and verify the six comparisons in S88. The --write option is for a separate regeneration directory.|
|partition_confirm.py|Match each candidate to the extended projection up to the observed interruption, and link selected paths and target digests for the four applications|
|opening_check.py|Check geometry, candidate ordering, common generation prefixes, decisions and blocks on each of the eight required-rack tests|
|handoff_check.py|Link each new plan at the three archived program entries with the original motions and their ordering|
|clock_effects.py|Find the first change in each definition of a motion prefix and recompute parent deltas|
|recompute.py|Run the linked numerical checks across all tables, including application, programming, recovery and timing|
|verify_files.py|Check file presence, sizes, CSV structure and integrity against the included records|

The default modes are the verification modes. Some scripts also contain authoring options such as --write for regenerating derived tables in a separate working copy. These options are unnecessary for review and can invalidate the supplied manifest.

## Scope

The archive provides a trace-level reproduction of the reported costs and outcomes. The stored prefix records support changes in check schedules only under the deterministic fixed-order assumptions in the article. No computation here performs inverse kinematics, reconstructs the full robot motion from hashes, emulates the controller database or establishes physical performance. Recreating the full study from geometry requires the specified releases, configuration changes, robot assets and original motion and event records. The study includes no physical material measurements. Repetitions, settings and permutations are descriptive comparisons within specified inputs.


