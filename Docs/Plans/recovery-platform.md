# A recovery platform that can explain what changed

**Decision requested.** Give the acquisition, civic and ML teams one way to admit a public record, and give the app one way to select a consistent release. Keep Prefect, PostgreSQL/PostGIS, S3-compatible storage and the weekly stage model. Move repeated analysis onto typed Parquet tables. Fund implementation in increments, starting with the LADBS fire permit table. Each increment has an exit test and can run alongside the existing path. [Implementation contracts and cutover gates](recovery-platform-contracts.md)

Consider what should happen when the City revises a permit it issued last month. A resident should see a revised forecast and the evidence that changed it. A planner should be able to rerun last week's analysis using the information available then. The model team should be able to score last week's *original prediction* against the newly corrected outcome. Today each of these jobs can select a different set of input files. A larger cluster would run the disagreement faster.

## What the archive tells us

Measurements below use existing public-source receipts held locally. The December 5, 2026 UTC daily capture completed 21 of 22 enabled sources. It captured 198,582 source rows. The lot forecast covered 5,793 destroyed residential lots. The partial release identifies the missing LADBS detail source. The separate retrospective scorecard used its own earlier December 5 receipt selection. Neither is an unattended live success. [Measurement commands](recovery-platform-contracts.md#reproduce-the-measurements)

| Experiment | Result | Architectural consequence |
| --- | --- | --- |
| Join the November 28 and December 5 fire permit tables on unique permit number | 8,002 → 8,073 permits. 74 appeared, three were absent, and all 7,999 common rows changed a field. Only 147 common rows changed any of 13 fields used for matching, dates or permit attributes. | Store the whole receipt. Subscribe consumers to the fields they actually use. Treat a missing row as an observation about this source until its deletion semantics are established. |
| Maintain counts by permit type, rebuild flag and zone use | Only 35 common permits moved between groups. Applying those moves, additions and absences to the previous counts reproduced **every one of the 142 groups** in the full December 5 scan. | A policy analyst can update a verified summary cheaply. A change irrelevant to this query can still affect a milestone or another consumer. |
| Apply the two existing qualification functions to the same matched, dated applications | The civic definition included 1,509 applications on 1,380 lots. The residential trajectory definition included 1,336 on 1,324. The latter set of lots was a subset. **56 lots change membership** simply by changing the question. | Publish the risk unit, policy version and denominator with a figure. Keep both definitions available to query. |
| Run both formats through the same grouping query | On an M4 Pro, five warm local reads had medians of 26.56 ms for gzip JSON with a Python counter and 1.59 ms for projected Parquet with Arrow. Both returned identical counts. All-column Parquet occupied 503,026 bytes against 728,415 compressed JSON bytes. Conversion from parsed rows took 286 ms. | Materialize typed columns once for repeated policy work. Retain native evidence for audit. This 16.7× result applies to this query, encoding and machine. |
| Revalidate the November 18–December 5 archive | Two local workers checked payload hashes, counts and the existing legacy type contracts for 622 completed receipts, 5,164,110 observed rows and 290 distinct source/payload hashes in 18.26 s. Every selected receipt passed. | Local decoding and type checking exceeded the six-hour target rate below. Publisher budgets, change detection, joins, publication and recovery still need an end-to-end trial. Repeated observations are included in the row count. |

The two-week replay from November 21 through December 5 scores **recorded stage attainment**. Eligibility depends on which stage the lot had reached at the origin. Brier is mean squared probability error, so smaller is better.

| Stage | Eligible lots | Expected | Recorded | Weekly model Brier | Always-zero Brier |
| --- | ---: | ---: | ---: | ---: | ---: |
| Applied | 4,114 | 19.91 | 16 | 0.003898 | 0.003889 |
| Issued | 4,601 | 31.00 | 20 | 0.003848 | 0.004347 |
| Foundation | 5,005 | 24.20 | 17 | 0.003127 | 0.003397 |
| Occupancy | 5,717 | 8.76 | 5 | 0.000885 | 0.000875 |

All five recorded occupancies were in Los Angeles. The model beat the zero-event reference on issuance and foundation, and scored worse on occupancy and application. One sparse endpoint supports keeping the weekly model for comparison and publishing event counts beside each score. The December 5 fit used 1,633,332 landmark rows derived from the lot histories. Those repeated rows add training signal but do not increase the number of independent occupancy events. Long-horizon accuracy remains unmeasured here. The partial December 5 operational scorecard had no matured prior forecasts of its own. [Aggregate results and receipt hashes](recovery-platform-baseline.json) · [Current score calculation](../../pipeline/openpali/daily/evaluate.py)

## Where the systems meet today

| Path | What works and should survive | Where the design must change |
| --- | --- | --- |
| Discovery and daily acquisition | The index has 133 entries, of which 22 have enabled snapshot contracts. The assessor entry has a separate cadence. ArcGIS freezes object IDs, Socrata verifies an independent row inventory, and the daily path verifies schema, counts and payload hashes. | A single filesystem lock spans collection through publication. Sources run serially. Socrata drops the row ID it used for the inventory from the normalized output. A downstream diff cannot always recover that identity. [Index](../DataIndex/sources.yaml) · [Collection](../../pipeline/openpali/daily/collect.py) · [Flow](../../pipeline/openpali/daily/__main__.py) |
| Civic ingestion and release | A second path orders seven adapters, four release-blocking. SQL already represents raw pages, record versions, identity links, observations and revisions. Civic publication advances current and last-known-good in a PostgreSQL transaction and mirrors the pointer afterwards. | Map each logical source and query scope to a receipt shared by both paths. Preserve distinct scopes and gates. Extend the existing release transaction to pin the products served together. [Ingestion](../../pipeline/openpali/ingestion/pipeline.py) · [Storage models](../../pipeline/openpali/storage/models.py) · [Release transaction](../../pipeline/openpali/publication/release.py) |
| Forecast training and scoring | The trajectory path replays dated snapshots and models weekly stage transitions for lots. The civic ML path already versions datasets and manually promotes an application-level issuance model. | Daily forecasting fits and predicts together. Historical training landmarks read a cleaned vintage that can contain facts first acquired later than the landmark. A filter on an event date alone cannot exclude those facts. Separate targets, freeze the fitted bundle and build features as known at each origin. Daily publication also revisits all earlier releases on each run. [Vintage selection](../../pipeline/openpali/daily/vintage.py) · [Weekly model](../../pipeline/openpali/trajectory/model.py) · [Application dataset](../../pipeline/openpali/ml/dataset.py) · [Daily publication](../../pipeline/openpali/daily/publish.py) |
| Map, API and scene | React pins its polygons and index to one evidence release. FastAPI also exposes civic and trajectory release routes. Spatial assets already carry rights and review state. | The evidence builder, daily channels and civic resolver have separate current pointers. An app joining the latest of each could show inconsistent stages. Scene imagery has its own asset lifecycle. Connect it by immutable reference and permit reviewed observations to enter the evidence path. [React loader](../../web/src/lib/api.ts) · [Evidence builder](../../pipeline/openpali/intelligence/build.py) · [Trajectory API](../../pipeline/openpali/api/routers/trajectory.py) · [Scene verification](../../pipeline/openpali/scene/verify.py) |

## Proposed operating model

```mermaid
flowchart TD
    I["Source contracts and host budgets"] --> P["Prefect acquisition workers"]
    P --> O["Private immutable objects"]
    O --> R["Verified receipt and work queue · PostgreSQL"]
    R --> A["Typed revisions · Parquet"]
    R --> G["Parcel and permit links · PostGIS"]
    A --> E["Civic observations and lot timelines"]
    G --> E
    E --> F["Point-in-time features and labels"]
    E --> Q["Versioned policy cohorts"]
    F --> M["Model bundles, forecasts and assessments"]
    S["Spatial asset registry"] --> V["Reviewed observation candidates"]
    V --> R
    S --> T["Scene manifest"]
    E --> L["Product release vector · PostgreSQL"]
    Q --> L
    M --> L
    T --> L
    L --> API["FastAPI · release-qualified reads"]
    API --> UI["Map, forecast and policy consumers"]
```

A *receipt* identifies what a source returned, when and for which query scope. A *release vector* identifies the exact versions of the evidence, cohort, model, forecast, scorecard and optional scene an app may use together. One authority for each decision lets acquisition, spatial processing and training use separate workers, schedules and resource limits. A request reads already published artifacts. Independent analyses can advance as soon as their own dependencies pass.

**Collection growth.** A replay of the December 5 cleaner read 11 of the 21 completed sources (138,457 input rows). The other ten were captured and verified but did not feed this lot build. Publish a source-to-consumer dependency table so a new collector has an identified beneficiary. Start with historical receipts and approved bulk exports. Rank candidate sources by marginal coverage of missing phases or jurisdictions, independence from existing feeds, key quality, freshness, rights and requests per useful change. The County policy document library, Malibu project stages and City inspections answer different questions. Several ArcGIS dashboards republish the same upstream records. Capture that lineage and measure marginal lot-stage coverage before adding a mirror. Prioritize candidates that can fill missing Malibu or unincorporated phase labels. In the current run 42,140 of 45,248 inspection rows had a matching permit and a usable date. The public-works rule retained 834 of 48,529 source rows after lot, date and permit-type checks. The latter uses a wider source footprint. Report geographic eligibility separately before attributing a low rate to the matcher. Extend geography through versioned incident boundaries and jurisdiction-scoped keys. Keep imagery in a separate byte and compute budget. A countywide permit count and a raster pixel cannot both count as one new recovery observation. [Source index](../DataIndex/sources.yaml)

**Adaptive updates.** Store the change in permit fields, resolve the previous and revised lot links, and recompute primary permit selection for both lots. Then recompute affected neighbors and shared pace inputs. A change to global pace can require scoring the entire cohort. Every daily close advances time in stage even when the publisher is quiet. Intraday updates reuse a pinned model, and an independent daily full rebuild checks the incremental result. A late correction creates new evidence and a new release while preserving what residents could have seen yesterday. Event time, observation time and output triggers serve different purposes in out-of-order processing. [Dataflow model](https://research.google/pubs/the-dataflow-model-a-practical-approach-to-balancing-correctness-latency-and-cost-in-massive-scale-unbounded-out-of-order-data-processing/)

**Policy work.** An analyst can fork the qualification rule, pin a receipt set and compare coverage, time in stage and forecast calibration across the two populations. The 56-lot difference above is a reproducible first review. A question about the *effect of a public policy* needs additional evidence about eligibility, implementation, actual exposure and comparable untreated units. The specification gives separate paths to publish a descriptive comparison or an effect estimate with its assumptions. [Policy analysis contract](recovery-platform-contracts.md#policy-analysis)

## What would count as 100×

| Outcome | Baseline | Proposed acceptance test |
| --- | --- | --- |
| Acquisition capacity | 198,582 inventory-checked rows in one partial daily run | Admit **19,858,200** source-row observations in a six-hour window on three consecutive scheduled days. Count each source/scope/native identity once per planned capture. Break out changed identities, new jurisdictions, duplicate mirrors and failed acquisitions. A distinct-receipt replay can establish processing capacity separately. |
| Useful evidence | No comparable marginal-coverage series yet | Instrument distinct previously unknown lot-stage facts, corroborations, corrections and cost per additional covered lot-stage by jurisdiction. Publish four baseline weeks before setting a growth multiple. A source with heavy traffic and zero marginal coverage moves down the queue. |
| Policy analysis | One verified grouping and one paired cohort comparison in this PR | Track distinct reviewed questions delivered per analyst-week for four weeks. Test at 1×, 10× and 100× that baseline at fixed reviewer hours and the same evidence/uncertainty standard. Report also jobs/hour and questions awaiting review. Re-runs of the same question count once. |
| Adaptation | Daily batch, with no measured receipt-to-release latency distribution | Target p95 of 30 minutes from *admitted material change* to compatible publication. Report publisher-to-capture lag separately. Require full-vs-incremental parity, freshness by jurisdiction, dropped-event count and model version on each sampled update. |

The archive trial processed 26% of the target-day volume. A no-duplication 100× replay needs another 14,694,090 real source-row observations beyond this sample. The single partial day sets an absolute engineering target. Re-estimate the operating baseline from four complete weeks and disclose both denominators. At today's mix, the volume target is **919.4 rows/s sustained for six hours**. The raw normalized files total 15,768,795 compressed bytes and 201,731,495 decoded bytes for one day. At 100×, that is 1.58 GB compressed/day, roughly 576 GB/year before replication, manifests, derived history, backups or imagery. For a publisher with 1,000 usable rows/page, 19.86M rows take at least 19,859 data requests. At one request every two seconds that exceeds eleven hours before inventory checks or retries. More workers on that host cannot meet a six-hour window at that budget. Widen coverage through independent sources, lawful bulk delivery or pinned publisher change feeds, and budget full inventory reconciliations explicitly.

There is a different ceiling if the *lot universe* grows 100×. At 5,793 lots the current dense reach and hazard arrays alone consume about 115 and 26 MiB. At 579,300 lots the same two arrays exceed 13 GiB, above the daily container's 12 GiB limit without counting training or other arrays. Batch inference over lots with the global inputs frozen, emit the requested quantiles and horizons per batch, then free the arrays. Evidence volume and lot count deserve separate load tests. [Forecast allocation](../../pipeline/openpali/trajectory/model.py) · [Current workload limits](../../infra/daily/cronjob.yaml)

## Investment and tradeoffs

| Decision now | Reason | Evidence that would change the decision |
| --- | --- | --- |
| Prefect for dispatch, PostgreSQL for idempotent work and release decisions | The existing Compose topology includes both services. Short claims and immutable outputs let workers fail independently. | If claim lag consumes over 10% of the 30-minute latency budget under sustained 100× tests after indexing/batching, test a broker with a transactional outbox against the same failure suite. |
| Immutable Parquet with PostgreSQL manifests first | A local column projection already improves the repeated query. The first team can operate the system with the existing store and Arrow dependency. | If concurrent writers/compaction block an hourly cohort refresh twice in a week, or manifest planning exceeds 10% of p95 query time, benchmark an Iceberg catalog on one table. Its snapshot commits and field IDs help within a table. The application still needs a cross-product release vector. [Arrow projection](https://arrow.apache.org/docs/python/generated/pyarrow.parquet.read_table.html) · [Iceberg specification](https://iceberg.apache.org/spec/) |
| Batch features, CPU inference and the weekly model as champion candidate | The public product reads a published forecast. The observed scarcity of occupancy labels sets a harder limit on model selection than training hardware. | Add a model or calibrator after rolling-origin evaluation clears predeclared stage and jurisdiction gates. Consider an online feature service when a concrete request-time decision has a latency requirement batch artifacts cannot meet. |

**First engineering commitment.** Pair a data engineer and a civic-domain reviewer on the permit receipt, two cohort definitions and one correction replay. An ML engineer owns training-origin parity. The API owner owns compatibility and rollback. Start on local storage with recorded responses. Expand only after the narrow slice reproduces the two populations, survives a killed writer and produces an explainable forecast revision. Shared deployment, spending and new collection permissions are separate decisions. [Delivery sequence](recovery-platform-contracts.md#cutover-and-rollback)
