# Changelog

## [Unreleased]

### Fixed

- When a chair only says "다음으로 갑시다" and the expert opens the next working paper ("담배사업법
  보고자료입니다."), the debate that follows is on that law. It used to stay under the bill before it,
  so a question about e-cigarettes found 1 remark of the subcommittee that decided on them. 전자담배
  and 합성니코틴 now also name one subject.
- A question like "전자담배 규제" no longer drops the remarks on 전자담배 that do not say "규제". What a
  question wants done ranks the remarks; only its subject is required.
- The decision on a merged version (대안) says how many of the merged bills the question found, not
  that it merged only those.

### Added

- `explore_issue` also looks for bills by their summary when only one or two titles name the subject,
  and says how many it added. It does not wait for them: summaries that were kept count at once, and
  the rest are read beside the minutes, for the end of the answer and for the next question. One
  question requests at most 1,000 summaries on the key of its user. When the daily number of requests
  of a key is used up, the answer says so.
- When neither the question nor a bill title tells which committee is in charge, the summaries that
  earlier questions have read decide. More everyday words name their committee, and 키오스크 and
  전동킥보드 are searched for by their legal names too.
- For bills found by summary, `decisions` says what became of the version a committee merged them into
  (대안): the committee's decision, the vote in the plenary and the promulgation. The bills themselves
  only say "대안반영폐기". One of their committee sittings is read besides the subcommittees.
- Bills are found by why they were filed (제안이유) when no title names the subject. The bills that
  regulate 비대면진료 are all called "의료법 일부개정법률안", so neither kind of answer found one of
  them. Exhaustive research now reads the official summary of every other bill of the committee in
  charge, selects the bills that are about the subject rather than mention it in passing, and adds
  the sittings that had them on the agenda, up to the merged version (대안) in the plenary. For
  비대면진료 that is 13 bills and their deliberation in three subcommittee sittings instead of
  none. From such a sitting only the items on those bills are evidence.
- `explore_issue` does the same when no title matches, for at most 6 seconds. Bills the committee has
  decided on are read first, since those were debated. Summaries are kept for the next question. The
  answer says how many of how many were read, and each bill found this way has its `purpose`.
- When nothing on the agenda names the subject either, the recent sittings that are read instead are
  those of the committee in charge, not of any committee. A date range that was asked for is still
  searched in full.
- `coverage.levels.bill_summaries` tells how many summaries were read and how many could not be.
- Audits (국정감사), investigations and hearings are read. They are published in datasets of their own
  that the server never opened: the 22nd Assembly alone has 454 audit minutes. `explore_issue` reads
  the audits of the committee in charge when the agenda search leaves fewer than four remarks, or
  first when the question says "국정감사에서". `search_speeches`, `list_meetings` and `get_speech`
  cover them too. An answer says how many audits were found and read. Exhaustive research reads every
  audit of the committees that handle the selected bills, or of the committee named in the question,
  and keeps the turns on the subject with the question or answer next to them. When no bill title has
  the subject and no committee is named, the words of the question decide whose audits are read:
  비대면진료 belongs to 보건복지위원회. The choice never narrows a search.
- `coverage.levels` tells what is complete in an exhaustive result that is "partial" as a whole: the
  official lists, the selected documents, and the documents whose title names something else.

### Changed

- Requests to the official API share open connections. Many small requests take a third less time, and
  a connection from before a server pause is never reused.
- Exhaustive research reads PDFs with PDFium and parses the complete minutes at once, as the quick
  answers do. A 61-page sitting takes 0.3 seconds instead of 5.5. Quotations keep their spaces, the
  running title of a page is no longer part of a remark, the attendance list is no longer part of
  the last one, a witness has their office, and a speech has the same ID in both kinds of answer.
  Page locators stay exact. The default `KBD_RESEARCH_PARSER_VERSION` is now `pdfium-pages-v1`.
- `get_research_status` and `get_research_page` no longer repeat every gap string of the coverage
  ledger. A finished run over eight committee sittings answered each status poll and each evidence
  page with 2.8 million characters; the same status is now about 9,000. `coverage.gap_summary` lists
  each kind of gap once with its record count, the axes it touches, its meaning, and an example, and
  sources that were not read come first. Each axis keeps `gap_reason_count` and `gap_reasons_hash`.
  **Clients that read `coverage.evidence.*.gap_reasons` must read `coverage.gap_summary`.**
- `explore_issue` answers in 2,000-10,000 characters instead of 50,000-90,000. The new default,
  `detail="standard"`, holds the bills, up to 12 leading remarks grouped by meeting with their
  official links, what was checked and what was not, and a list of the other remarks. `detail="full"`
  returns up to 48 remarks, and `detail="audit"` returns the previous payload. **Clients that read
  `answer_brief` or the raw arrays must now ask for `detail="audit"`.**
- The server instructions and the `explore_issue` description no longer demand two sentences per
  remark and every remark in the answer. They ask for a conclusion, the points at issue with short
  quotes and links, and the limits, in a readable length.
- `limit` is the number of bills. It no longer caps the remarks, so "법안 5개" does not reduce the
  evidence to five remarks. The default is 10.
- Find candidate meetings through the official agenda-title filter (`SUB_NAME`) instead of reading
  every agenda item of every committee. The full scan remains the fallback when no agenda title
  names the topic, and an agenda-title selection is never reported as a complete scope.
- Rank meetings that deliberated a topic (subcommittees, hearings, several matching agenda items)
  above long agendas that only list it, and rank bills by how rare the matched title word is.
- Let the official row count decide which literal words are too broad to page through.
- Disclose subject words that no selected bill or speech contains as a `subject_term_unmatched` gap.
- When no date was asked for and recent agenda titles do not name the subject, read the agenda
  titles of the whole Assembly term instead of only the current year.
- Send each fact once in a bounded answer above 48 KiB: citations no longer restate their row, turns
  no longer restate their thread, and unread candidate meetings are listed by date and committee. A
  speech that the brief already quotes in full carries a `quoted_in_answer_brief` marker instead of
  its `text`. Shorter answers keep their previous shape.
- Read minutes with PDFium (`pypdfium2`) on every host, in a separate process with a time limit. A
  177-page hearing takes about 4 seconds instead of 30, so hosted requests no longer give up on it.
  Poppler and pypdf remain the fallback, and review reports are still read as before.
- Show how far a pending bill has come: the committee and judiciary results are stored in fields of
  their own, summarized as `progress` ("상임위 수정가결(…) → 본회의 결과 없음"), and listed in the
  timeline. `status` stays "계류" until the plenary decides. Existing local databases gain the new
  columns when they are opened.
- The text copy of a tool result is no longer indented, and tools declare the result size that Claude
  Code may show inline.

- Look up bills and meetings, and download minutes, up to four at a time instead of one after another.
  Minutes are still stored in ranked order, so a question gets the same answer as before.
- Store the minutes of a meeting in one transaction instead of one per record (1,532 for a 177-page
  hearing). An error can no longer leave a meeting that is only partly stored.
- `live_refresh.elapsed_seconds` reports how long the bill search, the meeting search and the minutes
  took.
- `search_speeches` answers in about 6,000 characters instead of 20,000: the part of each speech on
  the subject, the speaker with their office, the bill under discussion and the official link.
  Speeches that say something come before "예, 맞습니다." under a matching agenda title. **Clients
  that read the complete speeches must now ask for `detail="full"`.**
- Answers name the office of a speaker: "조규홍(증인·보건복지부장관)" instead of "조규홍(증인)". The
  attendance list at the end of the minutes says which office a witness or an official holds. A name
  listed with two offices is left open.
- Tell apart bills that are examined together. The parser follows the announcements of the chair and
  the expert ("의사일정 제16항부터 제17항까지 ... 심사하겠습니다"), and each quoted remark carries its
  bill in `agenda`. Remarks made while several laws are open keep the joint label, and an answer says
  how many there are. Stored minutes are parsed again once (`korea-rules-v10`).

### Fixed

- The plenary that passed a committee's merged version (대안) was missing from the meetings of the bills
  found by summary. Rows of one meeting that have been put together start with the bill number, which
  the rule for merged titles did not expect.
- Calling a witness forward or stopping the clock is no longer quoted as a remark on the subject when
  a member, not the chair, says it.
- Every bill link in an exhaustive result opened an empty page, because it held the ID that this
  program uses instead of the official one.
- An answer that quoted audits kept from an earlier question also said that no audit was read.
- The core of an exhaustive result quotes what was said on the subject. It took the earliest record
  of each kind, which for speeches is the chair opening a sitting. At most two remarks of one person
  are quoted.
- Exhaustive research says how far a pending bill has come ("소관위 회부(…) → 소관위 상정(…) → 본회의
  결과 없음"). All pending bills were listed as missing a status, because only processed bills are in
  the status dataset. The bill list itself has the dates.
- Storing minutes no longer slows down as the database grows. Two foreign keys had no index, so the
  sixth long audit took 2.6 seconds to store and the first 0.15.
- Heads of agencies (이사장, 사장, 원장), nominees (후보자) and acting heads (직무대행) are recognised as
  speakers, and so is the surname 나. Their turns were stored inside the previous speaker's text. In
  78 cached transcripts the missed turns fell from 7,582 to 27 in audits and from 662 to none in other
  meetings. Stored minutes are parsed again once (`korea-rules-v11`).
- A member who introduces "산업안전보건법 개정안" in a joint debate is heard on that bill. Remarks that
  only name a law keep the joint label: most are about how it is enforced.
- Subcommittee minutes of the dedicated list are no longer reported as having no date.
- Exhaustive research on a broad question finishes. Merging 24,000 candidates took longer than the
  300 seconds a hosted function may run, so every attempt was cut off and the run gave up after six
  hours. Search patterns are compiled once instead of per candidate and the plan is read once per
  process, which takes the slowest merge to 8 seconds in a local run on official data. A merge that
  is cut off six times now fails instead of retrying 64 times.
- Exhaustive research on a law named by its full title selects that law. "채용절차의 공정화에 관한 법률"
  also selected every bill with 공정화 or 절차 in its title (245 bills instead of 40). An action word
  such as 완화 no longer selects bills by itself when the question names a subject.
- A failed research task logs its cause in the message, which is all that the hosted log shows.
- A remark on another bill of a joint debate no longer leads the answer on a named measure.
- Chairs who close one item and open the next ("모두 심사한 후 의결하도록 하겠습니다") are no longer
  quoted as evidence.
- Figures broken over two lines ("40.5%") and lists read aloud are no longer taken for agenda items.
- Exhaustive research no longer treats 관한 and 위한 as subjects. A question with the full title of a
  law ("... 공정화에 관한 법률") matched every law with such a title.
- `get_speech` and `get_speech_context` open a remark on a server that has not read its minutes. A
  hosted request that reached another instance answered "Speech not found".
- Subcommittee sittings of unrelated committees are no longer candidates when an agenda names the
  subject.
- Committees renamed during the 22nd Assembly are searched under both names. A bill lists only the
  new name of its committee, so questions on labor, finance or gender equality missed every meeting
  held under the old one: 채용절차법 found four meetings of eight. Exhaustive research does the same.
- When the best meetings say nothing on the subject, up to three more windows are read in the same
  request, and an answer without remarks says how many minutes were read.
- Remarks that share only a word such as "개정" with the question are no longer counted as omitted
  evidence. On a hosted server most of them came from other people's questions.
- The attendance list, voting rolls and reports printed after the closing note are no longer part of
  the last remark. They could be quoted as the words of the chair, and bills that were only listed
  there were linked to that remark. Cached minutes are read again once.
- A download that is interrupted no longer leaves a damaged file in the cache.
- A speaker label followed by a single space starts a new turn. In some 2024 minutes most answers
  were stored inside the previous speaker's text and could be quoted under the wrong name.
- Witnesses, reference persons, deputy heads, bureau directors and members recorded in Chinese
  characters keep a separate name and role ("증인조규홍" is now 조규홍, 증인), and an answer given by a
  witness is linked to the question.
- Minutes whose letters Poppler shuffled or whose first word it glued to the speaker label are read
  correctly.
- A dropped connection to the Open Assembly portal is tried again, instead of failing the answer.
- Supporting text longer than 100,000 characters no longer stops the bill ranking with an error.
- Everyday law names now find their bills. No official title contains 채용절차법 or 스토킹방지법, so 40 of
  44 common names found nothing, and some answers listed unrelated bills instead. The dictionary
  gains 40 reviewed laws and terms, each checked against the official bill list. Any other name is shortened
  step by step until the official search returns a bill, and `law_name_resolution` says which words
  were used and which laws they found.
- Remarks that only run a meeting ("정부 측 의견 말씀해 주십시오.") and sentences broken off after a few
  words no longer take the place of evidence. Short positions ("검토의견에 동의합니다."), votes, and
  replies to a question stay. `procedural_context_omitted_count` reports how many were left out.
- Speeches made while a bill was the only one under discussion count as evidence on that law even
  when nobody repeats its name, and so do speeches that cite its full title. Bills examined together
  are not told apart this way.
- A crowded stage keeps the turns closest to the evidence instead of the first ones it met.
- A judiciary-committee result is no longer listed as the final result in the bill inventory.
- Agenda text extracted from minutes no longer overwrites official bill metadata. A first request
  could lose proposer and dates and return the minutes PDF as the bill URL.
- "2026년에 발의된", "최근 발의된" and party names are no longer taken for a proposer's name, which
  rejected every bill.
- A bill number written inside a sentence always reaches the selected bills.
- Speech and bill search match Korean words with endings or compounds attached ("노동을", "노동자",
  "배달플랫폼"); speech evidence is matched on the subject and not on words such as "정도" or "문제".
- Reviewed abbreviations now reach the official titles that never contain them: 의대, 종부세, 공수처,
  방통위, 국정원, 김영란법, 중대재해처벌법, 노란봉투법 and 단통법 found no bill at all before.
- A bill that only a committee has dealt with is no longer reported as processed. The committee date
  was shown as the final processing date of a pending bill.
- Questions about a government answer rank ministers, officials and sworn witnesses first, and
  remarks that only run the sitting ("상정합니다") rank last.
- Long answers give up internal candidate lists and repeated excerpts before any bill.
- "의대 정원" no longer returns 수목원·정원 (garden) bills and speeches.
- Standing committees missing from the registry, including 교육위원회, are recognised by name.

## [1.1.2] - 2026-07-20

### Added

- A release-published production OAuth and exact-research smoke gate for the Claude.ai and
  ChatGPT-compatible 13-tool surface, with bounded deployment-version waiting, latency budgets,
  exhaustive evidence traversal and long-text hash verification, and no paid LLM credentials.

### Fixed

- Setup credential tests no longer read a developer's local `.env` or expose its value in a
  failing assertion.
- The public health response now includes the running release version so post-release automation
  can distinguish deployment lag from a ready 13-tool surface.

## [1.1.1] - 2026-07-18

### Changed

- Route explicit top-N and “about five” questions to the bounded live Open Assembly path even when
  an MCP client accidentally selects `start_research`; reserve durable research for explicit
  exhaustive, multi-term, or structured unsupported scopes.
- Reduce the representative 2026 AI question from noisy sentence-level bill searches to three
  reviewed title queries and collapse a full calendar year of meeting metadata to three official
  API calls. Broad overviews no longer download every selected bill's review PDF; targeted
  `get_bill_status` still returns the lossless documents.
- Publish the observed legislative-progress, topical-relevance, and linked-discussion signals used
  for a bounded importance ranking, including its non-exhaustive caveat.

### Fixed

- Treat “2026년에 발의된” as a hard proposal-date filter. A 2025 bill can no longer pass because
  its committee registration or processing date falls in 2026, and stale cached bills or speeches
  outside the checked year are excluded from the bounded answer.
- Keep status polling small instead of reinserting the same 100-item overview on every poll.
- Expose an official bill URL and the available official deliberation URLs per bill, plus explicit
  source requirements for synthesis and a missing-discussion disclosure rule.

## [1.1.0] - 2026-07-18

### Added

- Add an immutable catalog of the National Assembly's official date boundaries for terms 1–22,
  including the institutional gaps between elected Assemblies. Natural Korean term expressions,
  term ranges, 19xx/20xx calendar ranges, and exact historical bill numbers now produce the exact
  intersecting term partitions instead of being restricted to terms 19–22.
- Add exact, role-aware proposer scope to research contracts, fingerprints, job persistence, and
  final relevance decisions. Representative, co-proposer, and role-agnostic requests are preserved
  separately and checked against `RST_PROPOSER`, `PUBL_PROPOSER`, or their union with full Korean
  name boundaries.
- Add per-dataset, per-term `source_availability` derived from raw immutable partition provenance.
  Terminal states distinguish `records_found`, successful `no_records`, and `incomplete` collection
  without using relevance-filtered candidate counts as a proxy for upstream availability.

### Changed

- Keep term 22 as the fast default only when a request contains no explicit term, date scope, or
  exact bill number. Explicit term lists remain non-contiguous when requested; ranges expand in
  chronological order; calendar ranges include every official term they actually intersect.
- Treat proposer identity and an accompanying legislative topic as independent hard gates. The
  representative-only path may use the official `PROPOSER` request parameter for acceleration, but
  accepted rows are still independently verified. Co-proposer and role-agnostic searches collect
  the required bill universe rather than relying on unsupported upstream filters.
- Document the empirically observed source depths separately from supported planning scope:
  plenary 1+, committee 2+, bill/status 10+, dedicated subcommittee 16+, and expert review reports
  discovered dynamically per relevant bill. Committee metadata can itself carry subcommittee
  proceedings.

### Fixed

- Link meetings in proposer-scoped research only after a bill passes the exact role/name gate and
  the official meeting agenda contains that bill's exact seven-digit number. Similar topic text can
  no longer attach an unrelated meeting or revive a rejected bill.
- Return a terminal empty result only when collection coverage is complete. A successful raw zero
  is described as “No records found in this Open Assembly dataset”; unfinished pages, API failures,
  and unproven coverage remain `incomplete`/inconclusive instead of being presented as historical
  absence.
- Add an explicit cross-source caveat when the dedicated subcommittee dataset returns zero, because
  committee minutes can still contain subcommittee discussion.
- Route receipt-less Queue callbacks through the public receive-by-ID API and upgrade the official
  Queue SDK to 0.4.0. Already-processed or expired deliveries close successfully, while temporary
  lease/ticket conflicts remain retryable instead of being acknowledged and stranded until their
  visibility timeout. Genuine authentication and Queue infrastructure failures still fail closed.
- Match the Queue lease to the bounded 270-second worker (300 seconds with SDK renewal) and reduce
  ambiguous delivery backoff from ten minutes to 30 seconds. Redeliveries check the durable
  task-completion receipt before repeating work; normal and terminal retries are now capped at 60
  seconds instead of creating multi-minute blind spots.
- Run broad, non-exact discovery, deferred metadata, and official-text hydration as fixed,
  bounded sixteen-item coordinator shards on an isolated bulk lane. One global completion barrier
  per phase verifies its complete immutable metadata plan before advancing, and finalization still
  requires every write-once terminal document outcome. The public gateway publishes one retryable dispatcher
  instead of synchronously opening every discovery shard. Exact-bill work keeps its sequential
  readiness-gated windows.
- Stop polling every full-text document outcome while hydration is incomplete. Receipt-gated chains
  carry their verified boundary into finalization instead of re-reading the full receipt set. Hosted
  run outcomes now keep a verified compact reference instead of duplicating the complete parsed PDF
  text per investigation; finalization restores those global parsed objects in bounded parallel reads.
  This preserves every parsed page segment and extracted character while removing multi-megabyte
  per-run PUTs and repeated full-text status polling.
- Resolve a warm official-document cache through immutable pointer metadata plus Blob HEAD size,
  without transferring the preserved PDF body before reading its parsed result. The private,
  content-addressed, no-overwrite Blob store is the warm-path integrity boundary; the source hash is
  established when raw bytes are first preserved. Concurrent cold-cache parsers now adopt the same
  canonical immutable winner even when their observation timestamps differ, while any difference in
  source identity, parser version, page text, or warnings still fails closed.
- Publish new immutable Vercel Blob result shards with one atomic put-if-absent request. Duplicate,
  conflicting, and ambiguous committed writes still read back and verify the exact bytes, while a
  first-pass broad snapshot no longer pays a preliminary GET for every index and text shard.
- Include a validated research ID and a bounded, credential-free last-progress snapshot in failed
  production-matrix results so a stalled live job can be traced without exposing its user API key.
- Partition the 64-message production Queue ceiling into 24 exact/interactive leaf slots on
  `kbd-research`, 32 fully isolated broad-work slots on `kbd-research-bulk`, and 8
  exact/interactive coordinator and barrier slots on `kbd-research-control`. Broad coordinators,
  barriers, metadata, and PDF work cannot consume either exact queue's admission budget. The
  recovery cron checks the matching consumer group for all three deployment-pinned topics. These
  are admission ceilings rather than reserved project compute; the production acceptance matrix
  exercises six exact and two complete broad investigations separately.
- Keep the public `/mcp` endpoint and previously issued `/mcp/t/...` capability URLs unchanged;
  the three-lane Queue split is internal and does not require Claude.ai or ChatGPT users to
  reconnect.
- Ship the shared Queue callback as an explicit deployable JavaScript module instead of leaving a
  TypeScript extension in Vercel's emitted runtime import. CI keeps that module byte-for-byte aligned
  with its strict TypeScript source, and the pre-deployment bundle smoke imports all three generated
  Queue handlers to catch missing shared modules before production traffic reaches them.
- Update the Claude.ai and ChatGPT web-connection guides to the current official plan availability,
  menu paths, OAuth approval flow, per-chat activation step, and public `/mcp` endpoint.
- Coalesce hosted broad first-page preview publication into the single retrying discovery barrier.
  Page workers no longer rescan the growing all-partition prefix independently, removing quadratic
  private-Blob reads while retaining the observed-only early map whenever follow-up pages remain.
  Raise bounded immutable-page read concurrency from 8 to 16 and check/assemble independent source
  partitions in batches of 8. This does not increase Open Assembly API request concurrency, alter
  deterministic ordering, or omit any source record.
- Avoid a second global read of every generic document-task receipt after broad fixed-window
  barriers have already verified their own ranges. Finalization still reads and validates every
  write-once terminal outcome; any missing document keeps the snapshot unavailable and retryable.

### Known limitations

- Planning support for terms 1–22 is not a claim that every official dataset starts at term 1 or
  that the public service contains a complete historical full-text corpus. Official source families
  have different empirical starting points, and historical PDFs have not all been built, deployed,
  parsed, and operationally verified as one corpus.
- Expert review-report availability is dynamic per bill detail page rather than a complete term-wide
  inventory. A missing or unfinished per-bill lookup must not be generalized to all bills in a term.
- The eight-tool local live-cache compatibility surface remains bounded and live-first. Durable
  multi-term coverage accounting and `source_availability` are provided by the fully configured
  13-tool hosted research surface.

## [1.0.0] - 2026-07-14

### Added

- Add a durable, queue-backed hosted research workflow with five MCP tools for starting one job,
  polling it, reading a complete core-first map, paging the evidence inventory, and opening exact
  official-text ranges. A fully configured hosted server exposes 13 tools; the local live-cache
  compatibility server continues to expose eight.
- Add immutable job, coverage, overview, evidence-index, source-text, and document artifacts bound
  to one research contract, index revision, and build. Publish the bounded overview before the
  snapshot readiness marker and load only the catalog shards needed for each page.
- Add exact bill-text evidence and deterministic bill, meeting, document, speech, question, answer,
  and government-response connections with official URLs, source hashes, and locators.
- Add an optional revision-bound corpus recall path and hosted Blob composition. Missing, stale, or
  scope-incomplete corpus coverage fails closed to an explicit partial result rather than proving
  completeness.

### Changed

- Separate the normal user flow into complete map first, prioritized core sources second, selected
  source text on demand, and explicit exhaustive traversal only when the user requests every
  record. Fast orientation no longer means silently dropping non-core entities.
- Route long evidence by exact ID, character count, SHA-256, URL, and locator instead of returning a
  shortened preview. Stable cursors reconstruct every stored range without application-level text
  loss.
- Preserve natural-language intent while using deterministic date, term, committee, exact bill
  number, and relevance accounting. Coverage and pagination must both be complete before the tools
  permit a comprehensive claim.
- Update the local installer, documentation, runtime version, lock file, and GitHub source pin to
  `v1.0.0`.

### Fixed

- Publish a separately bound, observed-only first-page candidate map before broad discovery queue
  fan-out finishes. It is always labeled as incomplete (`metadata_inventory_complete=false`,
  unknown pending total, no substantive conclusion), while the original exhaustive discovery,
  source hydration, coverage accounting, and lossless evidence traversal continue unchanged.
- Bind complete-metadata pagination to an immutable `view_source_hash`, preventing a page walk from
  silently switching to the differently shaped final catalog when the snapshot becomes ready.

- Replace the hosted discovery and metadata checkpoints that duplicated every raw row and full
  rejected candidate with compact, readiness-gated boundaries. Immutable source pages retain the
  complete official payload, while accepted candidates, exact rejected identities and reasons,
  coverage accounting, resolver bindings, and deferred-work manifests remain restart-safe without
  repeatedly decoding a 50-70 MB run object.
- Persist generic write-once task-completion receipts after every worker's side effects. Queue
  redelivery can now distinguish a lost HTTP acknowledgement from unfinished work, skip duplicate
  coordinator fan-out, and avoid marking a late successful delivery as failed.
- Split Queue poison handling into ten normal attempts and marker-only later deliveries. Ambiguous
  network/timeout outcomes wait beyond the Python invocation limit before redelivery, exhausted
  messages never execute the expensive task again, and only a durable terminal marker permits an
  acknowledgement. Boundary-proven malformed messages and markers whose run has expired are
  acknowledged idempotently instead of being rescheduled until retention expires.
- Export the Queue consumer through the SDK's Connect-style Node callback required by a plain
  Vercel `api/*.ts` function. The previous Web-handler object built successfully but was never
  invoked by the production trigger, leaving accepted research jobs at zero completed pages.
- Write independent snapshot text, index, lookup, and overview shards with bounded concurrency,
  keep their manifests behind the completed shard set, and publish the summary as the final sole
  readiness marker. This removes the sequential Blob-write timeout while preserving idempotent
  crash recovery.
- Remove generic Korean instruction words from issue-term matching and cache deterministic query
  criteria during candidate resolution. Broad legislative questions no longer accept unrelated
  bills merely because they contain words such as “committee” or “official,” and the resolver no
  longer evaluates every rejected candidate twice.
- Build final bill groups and core bill bindings only from independently verified bill evidence.
  Bill numbers mentioned by a mixed meeting agenda remain available in immutable provenance and
  the evidence graph, but can no longer resurrect a resolver-rejected, unrelated bill in the
  answer-facing catalog.
- Keep exhaustive evidence traversal lossless while bounding each suggested follow-up page. The
  default next action now requests 20 inventory entries at a time, preserves the stable cursor
  until every entry has been visited, and opens long official text through exact hashed ranges
  instead of silently shortening it.
- Publish tiny page-readiness records only after their immutable raw source page, and check those
  fixed keys at incomplete discovery barriers instead of repeatedly downloading and decoding the
  full page bodies.
- Materialize accepted bills, status partitions, document work items, and bounded four-item route
  shards behind final readiness markers. Page, document, and finalization workers now read only
  their exact routing objects rather than decoding whole-run manifests once per task. Versioned
  compact state adopts in-flight legacy runs without write-once conflicts, while generation-bound
  600-second finalization claims prevent concurrent barriers from repeating full assembly and
  still permit crash recovery.
- Report the package release version in MCP `initialize.serverInfo.version` instead of leaking the
  installed MCP SDK version as the server version.
- Replace per-page and per-document whole-run completion scans with delayed, uniquely identified
  phase and finalization barriers. Concurrent workers can no longer all observe one another as
  incomplete and leave a research job permanently waiting after the last write.
- Bound hosted fan-out and Queue concurrency, chain broad partition/page/document publication, and
  run the worker in Seoul near the Open Assembly service. Excess work waits durably instead of
  creating an unbounded burst of Vercel Functions and Blob reads.
- Publish small write-once stage checkpoints for hosted status polling. New jobs require only three
  to five logical reads per poll and never scan partition pages, bill discoveries, or document
  outcomes merely to report progress; pre-checkpoint jobs retain the validated legacy fallback.
- Store the immutable research-job DAG in its own `job_state` artifact namespace, while reading and
  extending legacy `outcome` histories in place. Document inventories no longer amplify every job
  lookup, and orphan job events remain fail-closed.
- Read terminal document outcomes by their exact logical key and finalize the complete manifest in
  one barrier pass, eliminating quadratic outcome scans without dropping retry history or failed
  source coverage.
- Preserve legitimate duplicate-looking official agenda rows and reject only repeated complete
  pages, matching the Open Assembly client's source semantics without hiding pagination loops.
- Use the actual Vercel Blob 0.6 `list_objects` API and exhaust every cursor page for official
  document pointers and research artifact inventories, preventing hosted document jobs from
  failing SDK compatibility checks or silently omitting objects beyond the first list page.
- Treat a bodyless Vercel Queue HTTP 202 as a successful deferred publication, matching the
  official Queue SDK while retaining the task's idempotency identity for safe retries.
- Align wheel dependency metadata and official-source User-Agent versions with the v1.0 runtime,
  including direct cryptography and MCP 1.28 requirements used by the hosted OAuth path.
- Advertise every legislative research tool as read-only and non-destructive in MCP metadata, so
  ChatGPT plans and workspaces restricted to read/fetch actions can discover and enable them.
- Advertise and preserve `offline_access` through OAuth discovery, authorization, access, and
  refresh credentials so web connectors can retain access after the short-lived token expires.
- Read `ASSEMBLY_OPEN_API_KEY` during `kbd setup`, expose the documented `--api-key` fallback, and
  fail immediately without prompting in a non-interactive shell.
- Preserve bounded top-level Open Assembly error codes such as `ERROR-290` and `ERROR-300` instead
  of hiding them behind an unexpected-schema error, while continuing to redact credentials.
- Make matching existing Claude Code, Codex, and Gemini registrations idempotent while rejecting a
  conflicting command, and propagate a custom credentials path to the registered MCP process.
- Return a one-second bounded status-poll hint and raise the hosted MCP request budget so
  a normal long-form MCP investigation cannot be interrupted by its own progress checks.
- Match durable fan-out windows to the eight-worker Queue ceiling and remove the artificial delay
  between bounded windows, preserving complete traversal while eliminating serial four-item hops.
- Inline the bounded first candidate-map page in ready status responses, allowing web MCP clients
  to show useful progress without another serverless round trip while full source work continues.
- Seed the seven-part exact-bill plan directly and reserve the eighth initial Queue message for its
  delayed barrier, removing a measured coordinator hop without exceeding the worker ceiling.
- Package the push callback and cron recovery bridge through one real JavaScript runtime module so
  Vercel recovery no longer imports a missing TypeScript function entry after compilation.

### Known limitations

- The full official-record corpus revision has not yet been built, deployed, and operationally
  verified for the public service. Queries whose universe cannot be proven remain partial with
  explicit coverage gaps; `v1.0.0` does not claim a complete historical full-text index.
- Claude.ai and ChatGPT production-origin smoke tests cover dynamic registration, PKCE,
  `offline_access` refresh credentials, and the complete 13-tool read-only surface. Client plan
  entitlements, administrator policy, and approved-tool refresh behavior remain external.
- In-flight artifacts created before the strict `v1.0.0` schema do not yet have a migration path.
  Do not claim zero-downtime resumption of older research jobs.

## [0.9.3] - 2026-07-13 (untagged; included in 1.0.0)

### Fixed

- Allow the browser to return from the OAuth consent form to the exact registered Claude.ai or
  ChatGPT callback origin instead of blocking the redirect with the consent page CSP.
- Complete OAuth approval immediately instead of holding the browser open while the Open Assembly
  API performs a live validation request. Invalid credentials are reported on the first research
  request without delaying connector authorization.

## [0.9.2] - 2026-07-13

### Fixed

- Add MCP-standard OAuth 2.1 discovery, dynamic client registration, PKCE authorization, access
  tokens, and refresh tokens for Claude.ai and ChatGPT. Both now connect through the stable public
  `/mcp` URL instead of relying on a path capability that could register without exposing tools.
- Treat every seven-digit bill number in a natural-language question as an exact identifier and
  reject unrelated rows returned by fuzzy search or an upstream API response.
- Stop the web workspace before LLM synthesis when an explicit bill number cannot be verified,
  instead of substituting a different bill or review report.
- Forward the complete collected research evidence to the user's model without application-level
  character truncation or compaction.
- Increase answer budgets to 8,000 tokens by default and reject provider responses stopped at
  their token limit. Continue incomplete answers for up to three provider calls and combine every
  completed section, allowing long-form results without presenting a cut-off answer as complete.
- Keep backward-compatible personal MCP capability URLs in a stable path instead of a query
  parameter, while continuing to accept previously issued query-token URLs for legacy clients.
- Expand hosted research to as many as 20 relevant minutes PDFs and 50 matching speeches, include
  substantially longer expert-review excerpts, and scan every month from an explicitly requested
  bill's proposal through the present for chronological research.

## [0.9.1] - 2026-07-13

### Fixed

- Discover the Claude models available to each Anthropic API key and automatically choose an
  accessible Sonnet or Haiku model instead of assuming one fixed model ID.
- Distinguish Anthropic credit-balance, model-access, key-permission, rate-limit, and request-format
  errors without exposing raw provider responses or credentials.

## [0.9.0] - 2026-07-13

### Added

- A no-account Korean legislative research workspace at `/workspace` that connects one natural
  language question to live bills, status, expert review reports, subcommittee minutes, lawmakers'
  remarks, government answers, and verified official-source cards.
- Request-scoped OpenAI Responses API and Anthropic Messages API synthesis using each user's own
  LLM key, with provider-specific safe error handling and configurable model defaults.
- Session-only browser key handling without cookies or browser storage, per-request temporary
  research directories, JSON result export, strict response security headers, and a dedicated
  workspace request limit.

### Changed

- Corrected the security policy and roadmap to describe the already-shipped hosted user-key mode
  and the new two-key web workspace accurately.

## [0.8.0] - 2026-07-13

### Added

- English research requests with preserved original questions, Korean official-source search terms,
  and explicit `query_language`, `search_query_ko`, and `source_language` metadata.
- An optional `korean_query` argument for precise bilingual searches involving unfamiliar proper
  nouns, plus a built-in glossary for common legislative topics.
- MCP server instructions for English answers, faithfully translated quotations, Korean names, and
  claim-level official citations.
- Bilingual hosted connection and result pages, English prompts, and source-language guidance.

### Changed

- Updated the local installer source, demo badge, and client guides for `v0.8.0`.

## [0.7.1] - 2026-07-13

### Fixed

- Added a pure-Python PDF extraction fallback so hosted serverless MCP requests can parse official
  minutes and committee expert review reports without a system Poppler binary.
- Made `kbd setup` return a failure exit code when the selected client is missing or MCP
  registration fails instead of reporting command success.
- Validate each Open Assembly API key before issuing a personal hosted MCP link.
- Bound hosted requests to one relevant minutes PDF by default so a cold serverless request stays
  within the production execution window.

### Added

- Regression coverage for Poppler-free PDF extraction, failed client registration, and invalid
  hosted API keys.

## [0.7.0] - 2026-07-12

### Added

- Hosted Streamable HTTP MCP for ChatGPT and Claude web custom connectors.
- A no-install connection page that accepts each user's own Open Assembly API key and returns an
  encrypted personal MCP URL without storing the raw key.
- Request-scoped key isolation, missing-token rejection, connection rate limiting, and Vercel
  deployment configuration.

### Changed

- Web connection instructions now lead the Korean and English READMEs before local installation.

## [0.6.1] - 2026-07-12

### Fixed

- Replaced unavailable PyPI-based setup commands with a verified GitHub release install path.
- Registered local MCP clients against the pinned public `v0.6.1` source.
- Moved client connection and first-question instructions to the top of both READMEs.
- Removed unpublished registry metadata that pointed to a nonexistent PyPI package.

## [0.6.0] - 2026-07-12

### Added

- User-keyed live Open Assembly bill, status, meeting, and minutes research.
- Bounded lazy minutes ingestion into a private local SQLite cache.
- Secure setup command for Claude Code, Codex, Gemini CLI, and Claude Desktop.
- Live-check metadata and official citations in issue research results.
- On-demand discovery, PDF extraction, full-text search, and bill linking for official committee
  expert review reports.

### Removed

- Key-free prepared database and vector-index bootstrap.
- Rolling public data release and operator-keyed scheduled backfill.
- Prepared-corpus utility claims that did not measure fresh-cache live behavior.
