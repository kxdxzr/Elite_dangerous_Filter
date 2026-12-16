# Agent CLI 完整参考

本文对应项目源码中的一次性 JSON CLI。各版本可能不同；以实际目录中 `capabilities`、`describe`、`options` 的响应以及代码为准。CLI 与 GUI 共用多个搜索内核，但默认值和输出形式可以不同。它不是常驻服务，不需要 GUI、Tk 或启动游戏。

## 目录与运行环境

- 项目根目录示例：`E:\opencode\bridge\Elite_dangerous_Filter`；独立入口位于 `src\agent_tools\`。
- 每次启动一个 Python 进程，从 stdin 或 `--input` 读取一个 UTF-8 JSON 对象，输出一个 JSON 对象后退出。机器结果在 stdout；不要将 stderr 合并到 stdout 解析。
- Python 环境需能运行项目源码并安装项目依赖；多数搜索需要联网。无需为每次调用启动 GUI。
- 使用源码路径时，更新源码会影响之后的调用；单独解压目录是另一份文件，不会自动同步。
- 本文 PowerShell 示例假定工作目录为项目根目录，且 `python` 指向可用的 Python。其他程序应直接启动 Python 进程并用 UTF-8 字节发送 JSON，不要通过拼接 shell 命令传入用户内容。

```powershell
cd E:\opencode\bridge\Elite_dangerous_Filter
python src\agent_tools\get_system_bgs.py --describe
'{"system":"Sol"}' | python src\agent_tools\get_system_bgs.py --pretty
```

Windows PowerShell 5.1 的管道编码可能不是 UTF-8；非 ASCII 参数建议使用 UTF-8 文件及 `--input`，或由调用程序通过 stdin 明确发送 UTF-8。

## 发现能力与调用方式

统一分发器 `src\agent_tools\agent_cli.py` 使用完整请求：

```json
{"interface_version":"1","operation":"describe","arguments":{"operation":"search_hge"}}
```

```powershell
'{"operation":"capabilities"}' | python src\agent_tools\agent_cli.py --pretty
'{"operation":"options"}' | python src\agent_tools\agent_cli.py --pretty
'{"operation":"options","arguments":{"group":"hge_materials"}}' | python src\agent_tools\agent_cli.py --pretty
```

`capabilities` 列出操作和接口版本；`describe` 给出指定操作的参数概览；`options` 不带 `group` 列出选项组，带组名读取字段、材料、工程师或其他选项。每个具体工具也提供 `--describe`。不要把示例里的选项表当成永不变化的固定目录。

独立脚本通常直接接收参数对象：

```json
{"reference":"Sol","material":"improvised"}
```

需要请求 ID 或限额时改用信封；独立脚本不要求传 `operation`：

```json
{"arguments":{"reference":"Sol","material":"improvised"},"request_id":"example-001","limits":{"deadline_seconds":240,"return_rows":5,"fields":["name","distance","_hge"]}}
```

分发器对应：

```json
{"interface_version":"1","operation":"search_hge","request_id":"example-001","arguments":{"reference":"Sol","material":"improvised"},"limits":{"deadline_seconds":240}}
```

`--input FILE` 读文件；`--pretty` 仅改变 JSON 排版。`--describe` 是独立脚本支持的标志；分发器使用 `describe` 操作。

## 通用请求、响应和退出码

| 字段 | 含义 |
| --- | --- |
| `interface_version` | 当前 `"1"`；不传时采用当前版本，其他值会被拒绝。 |
| `operation` | 分发器必需；独立脚本由脚本名决定。 |
| `arguments` | 对象；不同操作参数不同。 |
| `request_id` | 可选，响应原样回传；调用方可用于关联请求。CLI 日志不记录它。 |
| `limits.return_rows` | 默认 200，范围 1–10000；限制响应结果行，不等于搜索的 `want`。超出时 `coverage.truncated` 为真。 |
| `limits.fields` | 非空字符串数组，对支持结果行投影的操作逐行选键；不存在的键为 `null`。不会减少上游搜索或网络响应体积。 |
| `limits.reuse_seconds` | 整数 0–30，默认 30。只对星系、站点、航母车位、工程师采购、途经路线的通用候选页生效。设为 0 时本次跳过候选页缓存读写；不清除已有记录。 |
| `output` | 请求顶层字段。`standard`（默认）和 `full` 返回原有结果行；`compact` 只保留行内标量和空值，省略数组和嵌套对象（包括 `_hge`、`_distances`）。显式指定 `limits.fields` 时按指定字段返回。 |
| `limits.deadline_seconds` | 可选有限时间预算，`0 < seconds <= 86400`；不设置时没有 CLI 自带截止时间。 |

常见响应带 `interface_version`、`application_version`、`operation`、`request_id`、`status`、`coverage`、`timings.seconds`，以及操作专用字段。错误响应含 `error.code`、`message`，部分含 `retryable`、`exception_type`；错误响应不保证有 `coverage`。可选的 `warnings`、`notes`、`errors`、`corrections` 为空时可能省略。

| `status` | 如何处理 |
| --- | --- |
| `ok` | 该操作按其自身完成规则结束；可能是达到目标数，不必然遍历全银河。 |
| `partial` | 查询覆盖不完整；已返回的数据可能有用，空结果不能证明不存在。 |
| `cancelled` | 收到停止信号／截止时间；部分操作可能保留已核实结果，也可能没有结果。 |
| `error` | 请求无效或操作失败；查看 `error.code`，不能把失败当成零命中。 |

退出码：`0` 为 `ok`／`partial`／`cancelled`；`1` 为 `invalid_request` 或 `unknown_operation`；`2` 为 `operation_failed`。进程被外部强杀、Python 启动失败或输入文件无法读取时，不保证产生有效 JSON。不要只看退出码，应同时解析 `status` 和操作专属 `coverage`。

`coverage.complete` 说明该操作的覆盖或结束条件，不是实时性保证。分页计数可能有服务端 10000 上限；`server_count` 不一定是完整宇宙中的精确数量。非有限浮点数在 JSON 中处理为 `null`。

启用候选页复用时，`coverage.page_reuse.hits` 表示本次命中页数，`max_age_seconds` 是最旧命中页的缓存年龄，`ttl_seconds` 是复用期限。只有相同 URL 和请求体的 gzip 候选页可复用，后续页还须匹配前一页版本；命中后重新解析并执行本地筛选。缓存位于独立的 `cli_search_pages_v1` 目录，最多 16 个槽，每槽压缩数据不超过 12 MiB。HGE 在线核验、全配件库存快照和其他工具自己的缓存不受此参数控制。

`search_systems` 和 `search_stations` 的 `coverage.termination` 区分 `exhausted`、`target_reached`、`page_limit`、`duplicate_page`、`cancelled` 和 `contradiction`。`target_reached` 与 `pages_exhausted` 两个布尔值分别表示满足数量和取完分页；`missing_fields` 列出无法复核的字段。请勿从 `notes` 文案推断状态。

## 超时、Bot 接入与日志

CLI 的 `deadline_seconds` 是**协作式**停止：代码在检查停止标志时退出；正在执行的网络请求不一定能立即中断。因此它不是严格的墙钟时间保证。Bot 的外部超时若直接杀进程，CLI 往往来不及输出最终 JSON。调用方可设置较早的协作式截止和较晚的硬时限，但余量没有绝对保证；应将超时显示为“查询未完成”，而不是“没有候选”。默认模式不流式输出结果；进度日志也不包含候选完整结果。

HGE 到达协作式截止后，不会发起下一页或新的材料商人查询；若当前星系页已成功返回，会继续对该页做本地核验，直至满足 `want` 或处理完毕，再返回已核实候选。仍在执行的请求可能延迟返回；若要求材料商人，截止后无法新发请求核验的候选不会计入。其他搜索操作不一定具有同样的整页处理行为。

HGE 返回的系统行可能包含大量天体／站点信息；通过 `limits.fields` 限制输出可缩小 Bot 接收体积，例如 `["name","distance","_distances","population","updated_at","_hge"]`。字段投影发生在搜索之后，不会缩短 Spansh 上游查询。

CLI 的 JSONL 日志默认在项目 `data\agent_cli.log.jsonl`；设置 `ELITE_FILTER_DATA_DIR` 时随数据目录，`ELITE_FILTER_CLI_LOG_DIR` 可单独覆盖日志目录。如果调用方给每次进程设置临时 `ELITE_FILTER_DATA_DIR` 并随后删除，要额外设置持久日志目录。CLI 日志默认包含 UTC 时间、进程号、操作、开始／结束、耗时、状态、计数和错误类型，不包含参数、请求 ID、完整结果或错误原文；不要假设可以用日志重建请求。

HGE 的 `hge_stage_start`／`finish` 记录半径和人口档，`hge_progress` 记录解析／分页进度，`hge_request_start`／`finish`／`error` 记录请求页码、耗时与数量。请求页码从 0 开始；进度页码依阶段而定。参考星系解析阶段的各个网络请求没有独立耗时。开始无结束可能是进程被杀、崩溃、仍在运行或日志写入失败；请求未结束也不能单独证明是 VPN 或服务端问题。日志仅追加，不自动轮转，需自行管理大小；失败只提示 stderr，不改变 JSON 响应。

## 单星系与本地位置

### `resolve_system`

输入 `{"name":"Sol"}`；返回 `system`、`coords`（`x/y/z`）、`corrected`、`source` 和可能的 `warnings`。参考名先精确匹配，高相似度候选可能自动纠错；无法可靠识别时报错并可能提供建议。坐标解析使用现有解析链，包括 EDSM 与 Spansh，不应将 `source` 字段解读为每个请求都只访问一个来源。

### `get_system_bgs`

输入 `{"system":"Sol"}`。返回单星系 `system`、`factions` 和 `faction_counts`，不进行附近搜索、不读 Journal、不提供或推断冲突区及对阵。派系包含 `name`、`allegiance`、`government`、`influence`（0–1）、`influence_percent`、`state`、`active_states`、`pending_states`、`recovering_states`、`controlling`。派系按影响力从高到低排序，未知排最后。

`faction_counts.by_state` 按主状态计数，`by_active_state` 按活跃状态计数（一个派系可计入多个状态）；`at_war` 按主状态或活跃状态含 War／Civil War 的派系计数。派系记录缺失或格式异常时为 `partial`，不能解释成无派系；个别数值也可能未知。拼写自动纠正会设置 `system.corrected` 并给出 `warnings`。`coverage.fetched_at` 是查询时间，`system.updated_at` 是 Spansh 星系记录更新时间，不是独立的派系更新时间。`limits.fields`／`return_rows` 不控制该响应。

### `read_current_system`

输入 `{}`，可选 `{"directory":"日志目录"}`。读取本机 Journal 最后确认的位置事件，返回 `system`、`timestamp`、`filename`、`source`；它是日志快照，不是实时遥测。默认目录为用户 Saved Games 的 Elite Dangerous 日志目录。调用方若不允许读取本机玩家日志，应禁用此操作，而不是猜测当前位置。

## HGE 候选：`search_hge`

可选启动参数 `--stream-hge` 使用 JSON Lines：每个已核验的新候选立即输出一行 `{"event":"candidate","operation":"search_hge","request_id":...,"result":{...}}` 并刷新；跨回退阶段按星系去重，遵守 `limits.fields` 和 `limits.return_rows`。最后输出一行 `{"event":"final","response":{...}}`，其中 `response` 是原有完整结果信封，包含状态、覆盖与全部返回候选，可能与先前候选重复，调用方应合并而非重复展示。默认不带参数仍只输出单个 JSON 信封。每行独立解析；中途没有 `final`（如进程被杀）必须视为未完成，不可把候选当作完整结果。候选仍不是实时 HGE 保证。标准输出仅协议数据，诊断在标准错误；输入仍为一个 JSON 请求，stdin 需结束。`--stream-hge` 下忽略 `--pretty`。

HGE 使用本地 SQLite 候选索引 `hge_candidates_v1.sqlite3`（源码默认 `cache/`；`ELITE_FILTER_DATA_DIR` 覆盖时使用该目录）。保存正人口、按具体材料核验匹配、星系记录更新时间不超过 24 小时的最终候选身份和坐标；超过 24 小时的记录不用于 HGE 查询，但不会仅因过期删除。默认分档搜索先核验人口大于 1 亿的缓存，然后搜索高人口线上档位；确认高人口档查完且目标未满时，再核验低人口缓存，不足则继续低人口线上搜索。候选均通过 Spansh 重新获取和核验，不直接返回缓存状态；失效候选不返回，网络核验失败不视为有效。累计达到目标就停止，否则用常规搜索补足并去重。缓存优先可能改变同组人口档／距离顺序，也不代表范围已全部扫描。各调用若使用不同数据目录则不共享缓存。

可单独设置 `ELITE_FILTER_HGE_CACHE_DIR` 指向持久目录，使 HGE 候选索引及同库中的星系共享快照在不同 `ELITE_FILTER_DATA_DIR` 间共享，不改变其他文件的隔离。HGE 和 PvE 保存已有 Spansh 响应中的星系基本信息及完整派系列表，不为填库增加网络请求；同名快照只保留最新一次，过期不删除。PvE 使用前核对完整性，按抓取时间判断 24 小时有效期；站点条件仍需站点详情，不从精简快照推断。HGE 命中候选仍需联网核验。抓取时间与 Spansh 记录更新时间分别保存，快照不代表实时游戏状态。

最简调用：

```powershell
'{"reference":"Sol","material":"improvised"}' | python src\agent_tools\search_hge.py --pretty
```

| 参数 | 说明 |
| --- | --- |
| `reference` | 参考星系；默认 `Sol`，可用明确的星系名称。 |
| `material` | `all`、`federal`、`military`、`improvised`、`imperial`、`pharmaceutical`、`proto_heat`、`proto_radiolic`；默认 `federal`。用 `options` 的 `hge_materials` 查看对应材料。 |
| `radius` | 正数 ly；**省略**时先 50，结果不足且正常完成可扩到 100。显式传入任何值（包括 50）均为严格上限，不自动扩大。 |
| `population` | 默认“至少 100 亿”；可传选项标签或与边界相等的数字，例如 `10000000000`。默认档位在允许扩半径之后，可逐级降至 10 亿、1 亿、1000 万、100 万。通过 `options` 查标签；不同于范围内所有整数都能作为档位。 |
| `freshness` | 默认“近 24 小时”；可传选项标签或对应小时数：1、3、6、12、24、48、72、168；也可选“不限”。 |
| `want` | 默认 5，1–10000；目标命中数，不保证达到。 |
| `max_pages` | 默认 25，1–10000；每次候选查询的分页上限，不是墙钟时限。 |
| `require_manufactured_trader` | 默认 `false`；设为 `true` 时还要核验同星系人造材料商人，可能增加网络请求。 |

`criteria` 描述实际应用的参数；发生回退时 `fallback` 描述请求值、应用值和阶段记录。`results[*]._hge` 给出规则命中的材料、控制派系、阵营、状态和时间证据。`coverage.scanned` 是处理量，不是实际 HGE 信号数量。规则按同一星系中与控制派系同名的派系记录判断；活跃状态可有多个，待定／恢复状态不作为当前状态。服务端按星系顶层阵营预筛选，再本地核验控制派系；若顶层阵营缺失或与控制派系记录不一致，可能漏掉候选。不按单一主状态筛选。

启用时效限制时，服务器先以所选时效再向前放宽 24 小时、向未来放宽 24 小时预筛选 `updated_at`，本地仍按实际时效严格核验并排除未来时间；选择不限时不下推时间。服务器索引与返回记录时间不一致或时间过滤语义变化仍可能导致漏候选，放宽范围不能完全消除这一风险。

扩大搜索半径时，只有原半径内同人口档已完整且未触及服务端计数上限，才在扩大阶段仅查询外圈；距离下限向内重叠 0.001 ly 并对结果去重。若内圈未完整扫描则不排除内圈；后续降低人口档仍覆盖整个新半径。

这些只是**基于 Spansh 记录的候选**：`updated_at` 是星系记录时间，不是 HGE 信号生成、过期或派系状态独立更新时间；不能保证现场有信号、材料掉落或库存。网络中断、服务端上限、分页上限和强杀均可能使结果不完整。

## 通用星系／站点搜索

`search_systems` 和 `search_stations` 均接收非空 `conditions` 列表；条件按 AND 组合。可选 `want` 默认 200、1–10000；`max_pages` 默认 25、1–1000；`page_size` 范围 1–500。字段列表分别用 `options` 的 `system_fields`、`station_fields` 发现。

星系、站点、HGE、工程师采购和途经路线的候选搜索默认从第一页起每页请求 500 条。`want` 控制目标命中数，满足后停止翻页。`max_pages` 按实际页数限制，`limits.return_rows` 与 `output` 只控制输出。

```json
{"operation":"search_systems","arguments":{"conditions":[{"type":"distance","ref_system":"Sol","max_ly":50},{"type":"field","field":"population","op":">=","text":1000000}],"want":20}}
```

常用条件形式：

```json
{"type":"distance","ref_system":"Sol","min_ly":0,"max_ly":50,"mode":"inside"}
{"type":"field","field":"allegiance","op":"in","values":["Federation","Alliance"]}
{"type":"field","field":"population","op":">=","text":1000000}
{"type":"field","field":"population","op":"between","min":1000000,"max":1000000000}
{"type":"field","field":"has_outfitting","op":"true"}
{"type":"field","field":"modules","op":"=","text":"Frame Shift Drive","class":["5"],"rating":["A"],"fresh_days":7}
```

比较操作包括 `in`、`not in`、`=`、`!=`、`contains`、`<`、`<=`、`>`、`>=`、`between`、`outside`、`true`、`false`；各字段适用的操作取决于字段类型。距离 `mode` 可为 `inside`／`outside`，允许开放边界，但范围外必须有有效边界。模组的名称、等级、级别、挂载方式在同一个在售条目上核对；站点出售条件支持 `fresh_days`、`discounted` 等，详见 `options` 的 `modules_condition_keys`。天体／站点条件组及星环条件的完整结构应查对应工具和当前源码，勿把本节简单字段格式当作所有复杂条件的 schema。

## 其他搜索操作

以下均可用同名 `src\agent_tools\<operation>.py` 和 `--describe` 调用；必要参数及常用选项如下。

### `search_carrier_parking`

输入 `{"reference":"Sol"}`；可选 `radius`（大于 0、最多 50 ly，默认 30）、`max_pages`（1–1000，默认 20）、`exclude_permit`（默认 true，只保留明确免许可星系）、`min_carriers` 和 `max_carriers`（非负整数，含边界）。结果按距离排列，`_carrier_count` 是 Spansh 站点记录中类型含 carrier 的数量，`_station_count` 是站点总数；站点或类型信息不完整时航母数为 `null`，设置数量上下限时未知数量不参与匹配。

`coverage.unknown` 是筛选许可和数量条件**之前**扫描结果中航母数未知的星系数；`coverage.complete` 表示候选分页是否完成，不保证站点记录完整或实时。结果支持 `limits.return_rows`／`limits.fields`，截断由 `coverage.truncated` 标记。**该功能不预测空泊位，也不保证航母当前数量。**

### `search_material_traders`／`refresh_material_traders`

`search_material_traders` 接收 `{"reference":"Sol","radius":200}`，从随程序提供的材料商目录按原始、人造、编码各选一处；默认参考星系半径 200 ly，不需要首次下载目录。每类优先选到站距离不超过 5000 ls 的最近站；只有该站比最近的超过 5000 ls 的站多出**超过** 100 ly 时，才选后者。没有可比较的近站时，回退到最近的到站距离已知的超限站。先比较整个目录再应用半径，避免把范围外但只多飞少于 100 ly 的近站忽略；到站距离未知的站点始终排除。参考星系若不在目录中仍需联网解析坐标。目录记录采集时间，站点服务可能变化，不保证现场可用或覆盖 Spansh 之外的站点。

维护者可用 `{}` 调用 `refresh_material_traders`，从 Spansh 分类别采集到 `data/material_traders.sqlite3`，仅全部页面和记录校验通过才替换该采集文件；它不会自动修改内置目录。`ELITE_FILTER_MATERIAL_TRADERS_DB` 可指定测试或维护时单独使用的目录文件。未启用自动更新。

### `search_technology_brokers`

输入 `{"reference":"Sol"}`，可选 `radius`（光年）；按 Human、Guardian、Sirius 和 Rescue 分类各返回一处符合 5000 ls／100 ly 规则的站点，默认不限半径。已建成的 `Dodec Starport` 按约定归入 Human，即使 Spansh 返回 Guardian；官方点名的五艘 Sirius 巨舰单列，不按 Spansh 的普通分类混入 Guardian。救援舰按固定名单约定视为完整，但未经独立全量核验，位置仅为采集时快照，不作实时跟踪；该假定记录在 `coverage.snapshot.coverage_assumptions` 中。数据库缺失时返回错误；查询结果和分组覆盖应查看 `coverage.snapshot.coverage`。

与材料商相同，每类没有到站距离 ≤5000 ls 的候选时，回退到最近的到站距离已知的超限站，再应用可选半径；到站距离未知的站点始终排除。

维护者可显式运行 `python src/build_technology_brokers.py` 采集候选文件；Dodec 数据使用距离分区绕开服务端计数上限。分页期间记录数变化或重复时保留已采集的记录，但将该类别覆盖标为不完整；无效响应、请求失败或无法绕开上限则终止采集，不自动发布。候选须另行校验后安装到 `assets/technology_brokers/default.sqlite3`；未启用自动刷新。

### `search_pve`

`{"reference":"Sol","radius":50,"search_mode":"missions"}`。`radius: 0` 表示不限；`search_mode` 为 `missions`、`res_systems`、`expanded`。可设 `min_factions`、`min_federation`、`min_empire`（0–8）、`source_faction`、`source_controller`、`target_controller`、`power`、`power_scope`（`source`／`target`／`both`）、`prefer_low`、`cnb_fallback`、`source_pad`、`source_station_max_ls`、`target_ring_max_ls`、`site_type`（`any`／`confirmed`／`low`／`reg`／`high`／`haz`）。数据包括 EDTools 来源／目的候选与 Spansh 补充信息；`coverage.confirmed_res` 与 `inferred_res` 区分明确证据和星环推定，不是实时任务板。

CLI 未指定时默认 `radius: 100`、`min_factions: 5`；`min_federation` 和 `min_empire` 默认均为 0，即不限定派系阵营。可显式传入其他值，包括 `min_factions: 0` 取消最低派系数。派系数量是根据来源星系的 Spansh 非无政府派系估计的潜在任务发布派系数，不保证实时任务板有相应数量的任务。

默认仅返回明确 RES（`site_evidence: "res"`）或有星环推定 RES（`"rings"`）的目标；不默认回退 CNB，不把资料未知当作符合条件。被排除的未知条目数见 `coverage.unknown_excluded`，若有未知条目被排除则标记 `partial`，不能解释为确认没有更多合格地点。可显式设置 `cnb_fallback: true` 启用原有 CNB 回退，或 `include_unknown: true` 保留地点未知的候选。星环推定不保证现场存在 RES；GUI 不受这些 CLI 默认值影响。

### `search_engineer_shopping`

```json
{"origin":"Sol","destination":"Khun","jump_range":30,"purchases":[{"name":"Frame Shift Drive","class":5,"rating":"A"}]}
```

必需起点 `origin`、工程师目的地或星系 `destination`、正数 `jump_range`、非空 `purchases`；每项需 `name`，可给 `class`、`rating`、`weapon_mode`、`discounted`、`fresh_days`。全部采购项必须在同一站满足。可选 `arrival_ls`、`max_extra_jumps`（默认 1）、`ignore_carriers`（默认 true）、`ignore_planetary`（默认 false）、`landing_pad`、`pledged_power`、`want`、`max_pages`。工程师目的地可从 `options` 获取；跳数是路线度量估计，不等于已验证完整航线。

### `search_full_outfitting`

`{"reference":"Sol","radius":100}`，可选 `other_discounts`、`neutral_ships`、`federal_ships`、`imperial_ships`、`guardian`、`special_equipment`、`require_discount`、`ax_weapons`、`universal_limpets`、`refresh`、`want`、`max_pages`。默认筛选已有本地快照；缺少快照时可能联网建立，`refresh:true` 显式重建且可能耗时。重建以 Sol 周围 20000 ly 为发现范围，另单独查询 Colonia / Jaques Station，不扫描 Colonia 周边；该站仍按记录库存和筛选条件验证。换参考点时只重算距离，不重新发现所有区域站点。快照可能过期，不保证现场售卖。

显式刷新时，若同一数据目录中有可读取的旧快照，CLI 可在目录版本、指纹、装备身份版本和完整性等检查通过后复用其中的配件规格目录；已安装的有效发布清单优先。站点库存仍重新搜索，不复用旧库存；旧目录无效则按原有缓存或联网流程处理。每次使用全新临时数据目录的调用无法自动访问其他目录的快照，因此不会自动获得此项加速。

### `search_waypoint_route`

```json
{"origin":"Sol","destination":"Achenar","groups":[{"kind":"fixed_system","system":"Sirius"}],"max_extra_ly":100}
```

`origin` 必需；`destination` 可省略或为空，路线在最后途经点结束。`groups` 为 1–6 个要求组，可用固定星系 `{"kind":"fixed_system","system":"Sirius"}`，或 `{"kind":"systems","conditions":[...]}`／`{"kind":"stations","conditions":[...]}`；每组都必须满足。可设 `max_extra_ly`（默认 100，仅有终点时）、`candidates_per_group`（默认 12，1–30）、`max_pages`（默认 5，1–100）。返回路线只在已获取候选池内优化，不证明银河全局最优；看 `coverage.pools` 和 `route_found`，完整候选池中无可行路线也可能是 `ok`。

### `search_colonisation`

例如 `{"reference":"Sol","radius":50,"want":20}`。可设 `populated_radius`、`populated_min_distance`、`minimum_value`、`value_field`、`body_mode`、`ring_mode`、`body_groups`、`ring_groups`、`want`。`value_field` 支持 `estimated_mapping_value`、`estimated_scan_value`、`landmark_value`；条件组字段和值见 `options` 的 `colonisation_*`。`coverage.unknown` 标记未知记录，未知不是已验证满足或不满足。

### `search_rare_goods`

`{"reference":"Lave"}`；默认参考星系必须属于 `rare_goods_sources` 列表，设置 `allow_unknown_source:true` 才绕过。可选 `power`、`all_powers`、`min_ly`（默认 200）、`max_ly`（默认 220）、`max_pages`。这是按势力与距离筛选站点，不保证现场库存；查看每行分组状态和 `coverage`。

### `search_midpoint`

`{"system_a":"Sol","system_b":"Achenar","want":20}`。两端必需；可设 `populated_only`、`exclude_permit`、`max_pages`（默认 10）。`want` 默认 20、范围 1–200。`coverage` 包含中点、两端距离和搜索完整性；分页不足时不能保证已找到最近的所有星系。

## 排障检查表

1. 用目标实际执行的 Python 和脚本路径运行 `--describe`／`capabilities`，确认不是旧的解压目录。
2. 检查调用方 cwd、stdin UTF-8、`ELITE_FILTER_DATA_DIR` 和 `ELITE_FILTER_CLI_LOG_DIR`；Bot 可能使用独立的临时环境。
3. 只解析 stdout 的单个 JSON；stderr 可单独记录诊断，但不要混进 JSON。
4. 先看进程是否被硬杀，再看 `status`、`coverage`、`error`、`notes`，不要把 `partial`、超时、空结果互相等同。
5. 查询 `data\agent_cli.log.jsonl` 中同一 `pid` 的开始、阶段和结束记录；注意 UTC 与本地时区。日志不包含查询参数，时间相近的并发调用需由调用方另行关联。
6. HGE 某请求 `start` 后长时间无 `finish`：只能说明尚未记录完成，可能是上游、连接、重试或进程终止；将 Bot 硬超时记录与 CLI 日志一起检查。
7. `limits.fields` 只减小最终输出，不缩小 Spansh 下载；无 VPN 与 VPN 的对比应固定参数、同时记录网络状态并多次测量。
