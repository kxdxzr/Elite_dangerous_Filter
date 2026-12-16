# Agent CLI (headless JSON interface) / Agent CLI（headless JSON 接口）

## English

For the detailed Chinese integration and operation reference, see [agent-cli-reference-zh-CN.md](agent-cli-reference-zh-CN.md). Use `describe` and `options` as the runtime source of truth for the installed version.

Available in the v0.1.5 `EliteDangerousFilter-CLI.zip` release asset. Extract it and run the scripts with Python 3.10+; the separate GUI executable is not a CLI executable.

The individual scripts in `src/agent_tools/` expose the GUI's search core as one-shot JSON tools. Choose the script by task, for example `search_pve.py`, `search_hge.py`, or `read_current_system.py`. Each accepts its argument object on stdin and prints one JSON response. Run a script with `--describe` to inspect its arguments. The shared implementation and the optional compatibility dispatcher `agent_cli.py` are also in that folder; no GUI or Tk import is required.

```powershell
'{"reference":"Sol","radius":300,"material":"federal"}' | python src/agent_tools/search_hge.py
python src/agent_tools/search_hge.py --describe
'{}' | python src/agent_tools/read_current_system.py
```

To specify limits or a request ID, send `{"arguments": {...}, "limits": {...}, "request_id": "..."}` instead. `--input FILE` and `--pretty` are also supported. The dispatcher below remains available for option discovery and compatibility.

### Calling convention

Send a UTF-8 JSON request on stdin, or pass `--input FILE` (`--pretty` indents the output). Exit codes: `0` when a response was produced (`ok`, `partial` or `cancelled`), `1` for `invalid_request`/`unknown_operation`, `2` for `operation_failed`.

```powershell
'{"interface_version":"1","operation":"capabilities"}' | & 'C:/software/anaconda/python.exe' src/agent_tools/agent_cli.py
```

A request is an object with `interface_version` (currently `"1"`), `operation`, optional `arguments` and optional `limits`:

- `limits.return_rows` — rows returned, default 200, maximum 10000 (extra rows are truncated and flagged via `coverage.truncated`).
- System, station, HGE, engineer shopping and waypoint searches request 500 candidates per page by default, including the first page. System and station searches accept `arguments.page_size` (1–500).
- `limits.deadline_seconds` — optional cooperative stop deadline (0 < seconds <= 86400), not a hard process timeout. Some operations cannot interrupt an in-flight request; partial verified results may be returned.
- `limits.fields` — optional non-empty list of row keys for the projection.
- `limits.reuse_seconds` — integer 0–30, default 30. System, station, carrier parking, engineer shopping and waypoint queries can reuse identical gzip candidate pages across CLI processes. Set 0 to bypass reads and writes. `coverage.page_reuse` reports hits and the oldest reused page age in seconds when enabled. This does not apply to HGE or full outfitting.
- Top-level `output`: `standard` (default) and `full` preserve existing rows. `compact` keeps only scalar and null values in projected result rows, including HGE stream candidates. Explicit `limits.fields` takes precedence. Example for a single tool: `{"arguments":{"reference":"Sol"},"output":"compact"}`.
- `search_systems` and `search_stations` report `coverage.termination`, `target_reached`, `pages_exhausted` and `missing_fields`. Reaching the requested count can succeed without exhausting all pages; `duplicate_page` means incomplete coverage.

A response carries `interface_version`, `application_version`, `operation`, `request_id`, `status`, `coverage`, `timings`, plus operation-specific fields such as `results`, `criteria`, `notes`, `corrections`, `errors`, `warnings`. `status` is `ok` (candidate pages exhausted or requested count reached), `partial` (coverage incomplete — this does **not** mean nothing exists), `cancelled` (deadline or stop signal), or `error` with `error.code` of `invalid_request`, `unknown_operation` or `operation_failed` (`retryable` and `exception_type` included; URLError/timeout/connection failures are retryable). Invalid requests never issue network calls. Non-finite floats are reported as `null`.

Each CLI process appends start/finish JSON lines to `data/agent_cli.log.jsonl` under the project root (or `$ELITE_FILTER_DATA_DIR/agent_cli.log.jsonl` when set). Records contain UTC time, process ID, operation, status, duration and available coverage/error codes; they omit arguments, request IDs, results and error messages. A start without finish may indicate termination, but does not prove its cause. Logging is best-effort; write failures go to stderr and do not alter JSON output. The file grows until manually managed.
Set `ELITE_FILTER_CLI_LOG_DIR` to override only the log directory, independently of the data/cache directory.
HGE additionally logs stage boundaries, candidate page progress and request start/finish/error with elapsed time; an unmatched request start can indicate an interrupted or stalled request, but does not prove the cause. Request page numbers are zero-based; progress events use the search engine's phase-specific page value. Reference-system resolution is logged as a progress phase, but its individual network calls are not timed.

### Operations

Offline: `capabilities` (protocol/app version, operations, limits), `describe` (one operation's argument schema), `options` (field/operator/enum discovery: `system_fields`, `station_fields`, `colonisation_*`, `hge_*`, `powerplay_powers`, `rare_goods_sources`, `engineer_destinations`, `engineer_module_specs`, and more), `read_current_system` (last confirmed position from local Journal files — the same source as the GUI "use current system" button, no network needed).

Network (Spansh unless noted): `resolve_system`, `get_system_bgs`, `search_systems`, `search_stations`, `search_pve`, `search_hge`, `search_engineer_shopping`, `search_full_outfitting` (local snapshot by default; `refresh: true` rebuilds it over the network; a missing snapshot also triggers a rebuild), `search_waypoint_route`, `search_colonisation`, `search_rare_goods`, `search_midpoint`.

Use `describe` for each operation's exact argument schema. Notable semantics:

- `get_system_bgs`: `{"system":"Sol"}` returns one system's Spansh faction influence (0–1 and percent), primary, active, pending and recovering states and counts. Names are resolved exact-first; automatic corrections appear in `warnings`. `coverage.fetched_at` is the query time, while `system.updated_at` is the upstream system record time, not a separately dated faction update. Missing or malformed faction records yield `partial`, not a confirmed absence. State counts count faction records; an active state can occur in multiple factions, and one faction can have multiple active states. `at_war` counts factions with War or Civil War as primary or active state. This is not live BGS and does not report or infer conflict zones or faction pairings. `limits.return_rows` and `limits.fields` do not apply to this single-system response.
- `search_hge`: `population`/`freshness` accept either the option label or a number equal to one option's bound (e.g. `freshness: 168`); see `options` group `hge_freshness_options`. Defaults are 50 ly and at least 10 billion population. When using those defaults and a normally completed query returns fewer than `want`, it first expands the radius to 100 ly, then lowers population stepwise to 1 billion, 100 million, 10 million and 1 million, merging results and stopping when enough are found. The response reports the applied values in `criteria` and the requested/applied values and stages in `fallback`; stopped or network-interrupted searches do not retry. Faction states come from system records, not live signal spawns.
  On cooperative cancellation, HGE checks a successfully received page locally up to `want` before returning, but does not start another page or a new material-trader lookup. A pending request can still delay cancellation; a hard process kill cannot return partial results.
  The server prefilters by system allegiance; missing or inconsistent system allegiance can exclude candidates even if the controlling faction record would match. The controller and its active states are verified locally.
  Omit `radius` to allow the default 50-to-100 ly expansion. If `radius` is supplied explicitly, including `50`, it is a strict bound; the population fallback can still apply within that bound.
  `want` defaults to 5 candidate systems; set it explicitly to request a different number.
- `search_engineer_shopping`: `purchases` is the list of everything to buy (AND semantics, not OR); each entry is `{name, class?, rating?, weapon_mode?, discounted? (default true), fresh_days?}`. `destination` accepts an `engineer_destinations` entry or a system name.
- `search_waypoint_route`: optimizes over the queried candidate pools only, never a galaxy-wide optimum; per-group pool completeness is in `coverage.pools`, and "no route over complete pools" is still `ok`.
  A mandatory named system is a group `{"kind":"fixed_system","system":"Sol"}`; every group is required and counts toward the 1–6 group limit. System names must resolve exactly.
  `destination` may be omitted or empty: the route ends at its last waypoint with no total-distance limit, `max_extra_ly` is ignored, and `direct_ly`, `extra_ly` and `final_leg_ly` are null. Candidate and page limits still apply.
- `search_rare_goods`: `reference` must be one of the 138 rare-commodity source systems (case-insensitive; see `rare_goods_sources`), otherwise the request is rejected unless `allow_unknown_source` is set.
- `search_full_outfitting`: filters the saved local snapshot; a result proves only that the snapshot's station list was filtered, not live stock. `refresh: true` rebuilds the snapshot first (long-running, network).
  A rebuild scans the existing Sol-centred scope and additionally fetches the named Jaques Station in Colonia; it does not scan the Colonia region. Jaques is included as a candidate, not an unconditional hit: actual recorded stock and all requested filters still apply. If the separate station lookup fails, the old snapshot is retained. Existing snapshots acquire this station on the next successful rebuild.
- `search_pve`: `coverage` distinguishes `confirmed_res` from ring-inferred `inferred_res`; RES evidence is labelled per row.
- `search_carrier_parking`: `{"reference":"Sol"}` searches 30 ly by default (maximum 50), excludes systems without confirmed permit-free access, and optionally filters inclusive `min_carriers`/`max_carriers`. Counts come from recorded station types; unknown counts are excluded when filtering. They are neither live counts nor evidence of available parking slots.

Machine-readable keys and error codes are English; human-facing `notes` follow the search core and are currently Chinese.

## 中文

详细接入、逐操作参数和故障排查见 [Agent CLI 完整参考](agent-cli-reference-zh-CN.md)。实际安装版本的参数和枚举请以 `describe`、`options` 为准。

已随 v0.1.5 的 `EliteDangerousFilter-CLI.zip` 附件提供。解压后使用 Python 3.10 及以上运行脚本；独立 GUI EXE 不是 CLI 可执行程序。

`src/agent_tools/` 按功能提供独立的一次性 JSON 入口，如 `search_pve.py`、`search_hge.py`、`read_current_system.py`。stdin 直接传该功能的参数对象，stdout 返回统一 JSON；用 `--describe` 查看参数。公共代码与兼容用的 `agent_cli.py` 分发器也在该子目录，不导入 GUI/Tk。

例如：`'{"reference":"Sol","radius":300,"material":"federal"}' | python src/agent_tools/search_hge.py`；读取位置用 `'{}' | python src/agent_tools/read_current_system.py`。需要限制或请求 ID 时传 `{"arguments": {...}, "limits": {...}, "request_id": "..."}`。也支持 `--input 文件` 和 `--pretty`。

### 调用约定

stdin 传 UTF-8 JSON 请求，或用 `--input 文件`（`--pretty` 缩进输出）。退出码：`0` 表示有响应（`ok`/`partial`/`cancelled`），`1` 表示 `invalid_request`/`unknown_operation`，`2` 表示 `operation_failed`。

请求为对象，含 `interface_version`（当前 `"1"`）、`operation`、可选 `arguments` 与 `limits`：

- `limits.return_rows` — 返回行数，默认 200，上限 10000（超出被截断并在 `coverage.truncated` 标注）。
- 星系、站点、HGE、工程师采购及途经路线候选查询默认从第一页起每页请求 500 条。星系和站点查询可指定 `arguments.page_size`（1–500）。
- `limits.deadline_seconds` — 可选协作式停止时限（0 < 秒 <= 86400），不是强制进程超时；部分操作无法中断正在进行的请求，也可能返回已核实的部分结果。
- `limits.fields` — 可选、非空的行字段投影列表。
- `limits.reuse_seconds` — 整数 0–30，默认 30。星系、站点、航母车位、工程师采购和途经路线查询可以跨 CLI 进程复用相同的 gzip 候选页。设为 0 跳过读写。启用时 `coverage.page_reuse` 返回命中页数和最旧命中页的年龄（秒）。不适用于 HGE 或全配件。
- 顶层 `output`：`standard`（默认）与 `full` 保留原有结果行；`compact` 只保留行内标量及空值，也适用于 HGE 流式候选。显式 `limits.fields` 优先。独立工具示例：`{"arguments":{"reference":"Sol"},"output":"compact"}`。
- `search_systems` 和 `search_stations` 在 `coverage` 中提供 `termination`（结束原因）、`target_reached`（已满足数量）、`pages_exhausted`（分页已取完）和 `missing_fields`（无法复核的字段）。满足数量可成功返回，但不代表已取完；`duplicate_page` 表示重复分页导致搜索未完成。

响应包含 `interface_version`、`application_version`、`operation`、`request_id`、`status`、`coverage`、`timings`，以及各操作自有字段如 `results`、`criteria`、`notes`、`corrections`、`errors`、`warnings`。`status`：`ok`（候选分页取完或达到所需结果数）、`partial`（覆盖不完整，**不代表没有更多命中**）、`cancelled`（deadline/停止信号）、`error`（`error.code` 为 `invalid_request`、`unknown_operation` 或 `operation_failed`，附 `retryable` 与 `exception_type`；URLError/超时/连接类错误可重试）。无效请求不会发起网络调用。非有限浮点数统一输出为 `null`。

每次 CLI 进程在项目根目录 `data/agent_cli.log.jsonl` 追加开始／结束记录；设置 `ELITE_FILTER_DATA_DIR` 时写入该目录。记录 UTC 时间、进程号、操作、状态、耗时和可用的覆盖统计／错误代码，不记录参数、request ID、结果或错误原文。有开始无结束可能是进程被终止，但不能单凭此确定原因。日志写入失败只向 stderr 提示，不影响 JSON 输出；文件会持续增长，需手动管理。
可单独设置 `ELITE_FILTER_CLI_LOG_DIR` 指定日志目录，不改变数据／缓存目录。
HGE 额外记录人口／半径阶段、候选分页进度，以及请求开始、结束或错误和耗时；请求开始后没有结束可能是请求阻塞或进程中断，不能单凭日志断定原因。请求页码从 0 开始，进度事件沿用搜索引擎对应阶段的页码。参考星系解析记录为进度阶段，不记录其中每个网络请求的耗时。

### 操作清单

离线：`capabilities`（协议/应用版本、操作、限额）、`describe`（单操作参数 schema）、`options`（字段/算子/枚举发现：`system_fields`、`station_fields`、`colonisation_*`、`hge_*`、`powerplay_powers`、`rare_goods_sources`、`engineer_destinations`、`engineer_module_specs` 等）、`read_current_system`（读本机 Journal 最近确认位置——与 GUI"使用当前星系"同源，无需联网）。

需网络（除注明外均为 Spansh）：`resolve_system`、`get_system_bgs`、`search_systems`、`search_stations`、`search_pve`、`search_hge`、`search_engineer_shopping`、`search_full_outfitting`（默认读本地快照；`refresh: true` 才联网重建）、`search_waypoint_route`、`search_colonisation`、`search_rare_goods`、`search_midpoint`。

各操作的精确参数用 `describe` 查看。要点：

- `get_system_bgs`：传入 `{"system":"Sol"}`，查询单个星系的派系影响力（0–1 原值及百分比）、主状态、活跃／待定／恢复状态和数量。优先精确匹配，自动纠错时在 `warnings` 明示。`coverage.fetched_at` 是本次查询时间，`system.updated_at` 是上游星系记录时间，不代表派系有单独的更新时间。派系记录缺失或格式异常返回 `partial`，不代表没有派系。状态统计按派系记录计数，同一派系可具有多个活跃状态；`at_war` 统计主状态或活跃状态为 War／Civil War 的派系数。数据不是实时 BGS，不提供或推断冲突区和派系对阵。该单星系响应不使用 `limits.return_rows`／`limits.fields`。
- `search_hge`：`population`/`freshness` 可传选项标签，也可传等于某选项边界的数字（如 `freshness: 168`），见 `options` 组 `hge_freshness_options`。CLI 默认 50 ly、至少 100 亿人口；使用默认值且正常完成但结果少于 `want` 时，先扩大到 100 ly，仍不足依次降到 10 亿、1 亿、1000 万、100 万并合并结果，足够时停止。响应里的 `criteria` 是实际使用的范围与人口档位，`fallback` 记录请求值、实际值和各回退阶段；停止或网络中断不触发回退。派系状态取自星系记录，不是实时信号刷点。
  协作式停止时，HGE 会对已成功收到的当前页继续本地核验，直到达到 `want` 或处理完该页，不再请求新页，也不会发起新的材料商人核查。正在进行的请求仍可能延迟停止；外部强杀无法返回部分结果。
  服务端按星系阵营预筛选，本地再核验控制派系及其活跃状态；若星系阵营缺失或与控制派系记录不一致，可能漏掉候选。
  省略 `radius` 才允许默认半径从 50 扩大到 100 ly；显式传入 `radius`（包括 `50`）时严格遵守指定范围，人口仍可在该范围内按规则回退。
  默认目标为 5 个候选星系；可显式指定 `want` 调整数量。
- `search_engineer_shopping`：`purchases` 是要买齐的全部商品（"与"关系，不是"或"）；每项为 `{name, class?, rating?, weapon_mode?, discounted?（默认 true）, fresh_days?}`；`destination` 可用 `engineer_destinations` 条目或星系名。
- `search_waypoint_route`：只在已查询的候选池内优化，不是全银河最优；各组候选池完整性见 `coverage.pools`，池完整但无路仍返回 `ok`。
  必经星系使用要求组 `{"kind":"fixed_system","system":"Sol"}`；每组都必须经过，计入 1～6 组的总上限，星系名称必须精确核实。
  可省略 `destination` 或传空字符串：路线在最后一个途经点结束，不限制总路程，`max_extra_ly` 不生效，`direct_ly`、`extra_ly` 和 `final_leg_ly` 为 null；候选数和页数限制仍然有效。
- `search_rare_goods`：`reference` 必须是 138 个稀有商品来源星系之一（大小写不敏感，见 `rare_goods_sources`），否则拒绝请求，除非设置 `allow_unknown_source`。
- `search_full_outfitting`：筛选已保存的本地快照；结果只证明"快照名单已筛完"，不证明实时库存。`refresh: true` 会先重建快照（耗时长、需网络）。
  重建时仍扫描原有 Sol 范围，另单独查询 Colonia 的 Jaques Station，不扫描 Colonia 周边。该站仅作为候选，仍按实际库存记录和全部筛选条件核验，不保证必然命中；单站查询失败时保留旧快照。已有快照将在下次成功重建时加入该站。
- `search_pve`：`coverage` 区分 `confirmed_res`（明确 RES）与星环推定的 `inferred_res`；逐行标注地点证据。
- `search_carrier_parking`：输入 `{"reference":"Sol"}`，默认 30 ly、最大 50 ly，默认只保留明确免许可星系；可用 `min_carriers`／`max_carriers` 按含边界的数量筛选。数量取自已收录站点类型；数量筛选时排除未知值，不是实时数量，也不能证明有空泊位。

机器字段与错误码为英文；人类可读 `notes` 沿用搜索核心文本，目前为中文。
