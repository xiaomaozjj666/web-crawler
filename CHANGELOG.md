# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **本地运行产物的保留与安全清理**：新增 `db.prune_finished_tasks(older_than_days=90)`
  ——只删除 `success` / `error` / `cancelled` 终态任务并级联清结果，
  `running` / `paused` / `cancelling` 永不进入删除范围，UI 跑任务时清理不会
  影响在途记录；`vacuum=True` 可选回收空间（需空闲）。新增
  `docs/guides/maintenance.md` 明确 `crawler_data.db` 的保留期与「不要手工删
  `.db`/`-wal`/`-shm`」边界，以及 `.research/` 等本地产物的归档策略（超 30 天
  或 20 MB 压缩为 zip + MANIFEST，保留 1 年）。本机 `.research/` 已完成归档：
  223 个文件 18.49 MB → 3.59 MB，SHA-256 写入清单。本机启动器
  `启动爬虫-满血版.cmd` 改为**默认安全模式**，Power Mode 需显式 `--power`
  并先打印醒目警告（该文件不入库，仓库入口仍是 `-m web_crawler.app.ui`）。

- **`--extract-markdown` 结构化 Markdown 输出**（对标 GitHub 趋势榜
  firecrawl 的「网页 → Markdown」核心卖点）：新增 `extract_markdown()` 与
  `--extract-markdown`，把正文容器渲染成保留语义标记的 Markdown——标题层级、
  有序/无序列表（含嵌套缩进）、链接、强调、行内代码、`<pre>` 代码围栏、
  带分隔行的 MD 表格、引用块、块间空行；容器选优与骨架剥离复用
  `extract_readable_text` 同一套逻辑，中文行内拼接沿用统一空格规则。
  产物按主机/路径存 `extracted_markdown/*.md`，与 `--extract-text` 相互独立。
  Web UI 同步新增「正文 Markdown」开关，配置导出/导入与任务重试均可往返；
  未开正文提取时「页面提取」用 Markdown 原文兜底展示。
- **并发硬上限**：`--workers` 收敛到 1–64（CLI 超限按参数错误退出；编程/UI
  调用钳制并 warning），使线程数、每线程连接池与 `--render-js` 的浏览器
  进程数保持在可控范围；渲染页扫描额外封顶 8 个 Chromium，下载阶段不受影响。
- **子资源与 WebSocket 的 SSRF 门禁**：导航守卫此前只校验 document 请求，
  页面脚本可用 fetch/XHR/WebSocket 直达内网与云元数据地址。现在子资源与
  ws/wss 同样过门禁：与已放行文档同 host 的直接放行，跨 host 按 host 缓存
  判定结果后拦截；`data:`/`blob:`/`about:` 等内联 scheme 不判定，`file:`
  等一律 abort。拦截记入 `blocked_resources`（不拖垮整次任务）。
- **`--download-linked-data`**：把 `<a href>` 指向的数据文件（csv/tsv/json/
  jsonl/xlsx/xls/parquet/sqlite/db）作为可下载资源；默认关闭，避免把普通链接
  批量下载。UI 同步新增开关，配置保存/加载与入库白名单补齐。用于打通
  「爬虫抓数据 → 数据分析」链路（已用本地 GBK CSV 做端到端验证）。
- **离线验收性能**：目录解析与文件类型检查增加缓存（含词法包含快路径），
  201 页 / 20,200 引用的合成归档从 **31.9s 降到 1.53s（20.8×）**，判定结果不变。
- **离线归档静态验收（`--verify-offline`）**：从 `offline_pages/index.html`
  出发，检查可达的 HTML / CSS / meta 资源（`og:image`、`twitter:image` 等）/
  link 预取（`prefetch`、`prerender`、`apple-touch-icon-precomposed`）/ iframe
  srcdoc / SVG / meta refresh；区分 `missing`（目标不存在）、`outside`（盘符、
  `file:` 等明确越界）、`unverified`（目录引用、站点根路径、非 UTF-8、超限）
  与 `remote`（仍指向原站）。路径经 `unquote` + `normpath` + `resolve` 双重
  包含校验，阻止 `..`、`%2e%2e`、反斜杠、symlink 逃逸。采集后自动执行并写入
  `run_report.json/md/html`、`summary.txt` 与任务详情；也可对已移动的归档单独
  复验（`--verify-offline ./crawler_output --json`）。「未生成索引」记为
  `limited`/`unverified`，不再伪造成「缺失 1 项」。
- **应用层 CLI 新增 `--render-js`（无头浏览器渲染路径）**：页面扫描走库级
  `DynamicFetcher`（Playwright Chromium + 导航逐跳守卫）渲染完成后再解析，
  适配 JS 单页站与拒绝纯 HTTP 的站点；渲染失败自动退回普通 HTTP 抓取并记
  warning，页面扫描独享此路径、资源下载仍走流式管线。渲染 fetcher 按线程
  缓存复用（浏览器进程昂贵），crawl 收尾统一释放防泄漏。2026-11 竞品调研
  实测：help.openai.com 对纯 HTTP 与 `--stealth` 均 403，`--render-js` 一次
  通过并取回完整官方文档；tableau.com 的行为级 JS 挑战仍 403（诚实边界，
  不做绕过）。UI 同步新增「JS 渲染（无头浏览器）」开关，配置保存/加载、
  入库白名单随之补齐。
- **`--stealth` 补齐 UA 配对**：TLS 指纹伪装成浏览器预设时，User-Agent 也
  自动换成同族浏览器形态（仅当用户未显式指定 `--user-agent`）。此前指纹是
  Chrome、UA 却是爬虫默认值，反爬侧一眼识破——julius.ai 实测：chrome131
  指纹 + 爬虫 UA 403，UA 配对后 200。robots.txt 请求同步吃到 `--stealth`
  / `--proxy`（`make_robots_parser` 新增 `control_args` 透传）。
- **正文提取保留块级结构**：`extract_readable_text` 改为段落/标题/列表项
  各占一行、行内标签不打断段落，并剥离 script/style/form 与 nav/header/
  footer/aside 页面骨架、去掉连续重复行——提取结果可直接作为 LLM/人工
  阅读的分析输入（此前 2.8 万字符被压成 0 换行的单行，噪音占比 95%+）。
- **正文容器按内容量选优**：article/main/常见内容容器多候选并存时按可见
  文本量取最长者，不再盲取第一个 `<article>`——julius.ai 产品页实测首
  article 仅 111 字而 main 有 1416 字，盲取会截掉 92% 正文。
- **导航守卫预检瞬时失败重试**：重定向预检链「没走完」（网络抖动/超时）
  时整体重试至多 3 次（间隔 0.5s）再失败关闭；blocked 目标是确定性结论，
  立即返回不重试。julius.ai 实测修复前约 1/4 概率被 `UnsafeTargetError`
  「预检未完成」误拦，修复后连续 12 次渲染全过。预检异常同步从静默改为
  warning 留痕（fail-closed 拒绝此前查不到原因，无法区分危险目标与抖动）。
- **JS 壳页面正文为空不再静默**：`--extract-text` 抽出 0 字时记 warning
  并提示 `--render-js`（docs.trae.ai 1.87MB 页面此前 0 字仍 status=success）。
- **内嵌 JSON 状态块正文兜底**：可见文本极少（<200 字）时自动从
  `<script type="application/json">`（Next.js `__NEXT_DATA__` / Nuxt
  `__NUXT__` / `__MODERN_SERVER_DATA__`）与 `window.__INITIAL_STATE__ = {...}`
  这类 JS 赋值（React Router `_ROUTER_DATA`）中递归提取正文候选，过滤
  URL/代码/配置值并去重。实测 docs.trae.ai/solo 从 0 字恢复到 10,267 字；
  可见文本充足时仍以 DOM 正文为准。
- **robots / sitemap 回落校验**：`/robots.txt` 返回非 robots 内容（SPA
  首页回落）时告警「does not look like a robots file」；`/sitemap.xml`
  返回非 XML 时告警「non-XML content」——此前两者都表现为「静默 0 发现」
  或只剩 max-bytes 类误导信息。
- **Quill delta 富文本解析**：内嵌状态块里的 `{"ops":[{"insert":...}]}`
  与裸 ops 数组按 delta 语义还原成正文行；短 insert 片段（如 `SKILL.md`
  这类行内代码）不再被长度下限吞掉。SSR 状态树递归深度上限从 12 提到 24
  （Trae 正文在 15+ 层嵌套之下）。实测 docs.trae.ai/solo 由 0 字恢复到
  1.8 万字符、/solo/skills 恢复到 2.5 万字符。

### Changed

- **页面扫描改为异步并发管线**：`crawl()` 的页面扫描从「逐页串行」改成
  asyncio 调度 + 固定大小线程池（`--workers` 同时控制扫描与下载并发）。
  事件循环独占待扫队列、去重、robots/域过滤、限速账本与 `--resume-crawl`
  状态快照（单写者，语义与串行版一致）；阻塞的 HTTP/渲染抓取与 HTML 解析
  在工作线程执行。`--max-pages` 计数、取消/暂停、状态保存节流（每 5 页 +
  最小间隔 + 队列耗尽）与既有行为对齐；`--render-js` 的浏览器实例散落在
  worker 线程，收尾由登记表统一关闭（此前只清当前线程会漏关进程）；
  库级 `Fetcher`（连接池/会话）同样登记并在 crawl 收尾统一 `close()`，
  修掉 worker 线程退出后靠 GC 才释放连接导致的 unclosed socket。
  全量依赖档实测覆盖率 97.45%（`test-extras` 门禁从 96 恢复到 97）。
- **robots 抓取失败不再静默**：记 warning 后按「无限制」继续（行为兼容），
  但日志留痕——此前 403 会静默变成全放行，合规结论无法复核。
- **HTTP 403/401 错误提示指向有效方向**：直接建议 `--stealth` /
  `--render-js` / `--proxy`，不再笼统「检查 URL、DNS、网络」。
- **成功率不再假 100%**：页面失败导致 0 资源时 `success_rate_percent` 报
  0%（此前显示 100.0）。
- **仅列出模式有明确建议**：`--list-only` 且全部资源只登记不下载时，建议区
  给出「本次仅生成资源清单」而不是「本次运行状态正常」，避免把 0 下载
  误读为失败或误读为下载全成功。
- **mailto/tel/javascript 链接不再刷告警**：页面链接与资源提取在进入
  `normalize_url` 前按 scheme 过滤；`normalize_url` 的拒绝日志从
  「seed URL rejected」改为通用「URL rejected」（它同时服务种子/页面链接/
  资源三类输入）。实测文档页的 mailto 链接此前会逐条刷 warning。
- **`run_report.json` 的 `config` 块新增 `stealth` / `impersonate` /
  `render_js` / `proxy`**：事后可审计每一批抓取的反爬姿势（此前两批
  run_report 因缺 stealth 字段无法对照区分普通/隐身运行）。

### Fixed

- **ReverseAgent / `solve_url` 的浏览器指纹 OS 默认跟随本机**：
  `ReverseAgentConfig.os_name` 与 `web-crawler-reverse --os` 的默认值由写死的
  `"windows"` 改为 `None`（Web UI 下拉新增「本机系统（自动）」并设为默认，
  显式选择仍原样生效），`CaptchaManager.solve_url` 不再强制 Windows 指纹。
  Camoucat 0.5.13 随附的 camoucore 0.10.0 在标准版上只渲染本机身份，Linux /
  macOS 主机指定 Windows 指纹会在启动时抛 `UnsupportedOSSpoof`——2026-12-31
  的 Nightly 两条 slow e2e 因此变红，Docker / Linux 用户则是 `ReverseAgent`
  与 `solve_url` 直接不可用；Windows 主机行为不变。
- **[Security] 认证安全磁盘缓存隔离与默认路径流式 `max_bytes` 硬限额**：
  `CacheMiddleware` 对携带认证/凭据头（`Authorization` / `Proxy-Authorization` /
  `Cookie` / `X-API-Key` / `X-Auth-Token` / `X-Access-Token`，含
  `fetcher.extra_headers`）、URL userinfo 或 `auth`/`cookies` 的请求默认跳过
  缓存读写，并遵守响应 `Cache-Control: no-store` / `private` 不落盘；同时提供
  `cache_authenticated`、`cache_scope`（实例级与 `request.meta["cache_scope"]`）
  与 `vary_headers` 显式隔离分桶（域分离 + 长度前缀 SHA-256，凭据明文永不写入
  `.meta.json`）。`Fetcher` / `AsyncFetcher` 的默认 64 MiB `max_bytes` 路径
  （含携带 `params` / `data` / `json` 的请求）现统一改为流式分块读取，超限瞬间
  中止并关闭连接（不再先读完整包再校验），并修复真实 `httpx` 流式请求路径
  （改走 `build_request` + `send(stream=True)`）。
- **[Security] SSRF 旁路统一收口与 `max_bytes` 流式硬限额**：旧 Crawler 入口与
  robots 抓取统一接入 `validate_url` 并改为手动逐跳重定向校验；JS 下载 / robots /
  agent 旁路并入主 SSRF 防护；Docker 默认绑定回环并收紧 Host 校验；显式自定义
  `max_bytes` 的无 body 请求走流式读取并在超限时中途截断（默认整包路径不变）。
- **bench 的 `AutoThrottle.note_response` 超阈告警（advisory）**：CI 实测
  1.283 µs/op，超 1.0 µs 基线 28%。该条目是 Spider 抓取路径的限速账本反馈
  （每次下载一次），`spider/autothrottle.py` 自 49f0159 起未改动，与近期
  并发扫描改造无关——同一次运行里未改动的解析类条目也整体慢约 40%
  （`Selector(str)` 0.63 vs 0.45），同一份代码在 5 次 CI 运行里落在
  0.84–1.28 µs，属共享 runner 的测量噪声。处理：单域账本 `_DomainState`
  改 `slots=True`（免逐域 `__dict__`），热路径的字典/上限/系数提到本地变量；
  同进程交错实测 0.445→0.40 µs（约 10%）。本条目迭代数 10k→200k，把测量
  窗口从 ~10 ms 拉到 ~60 ms，读数不再由调度抢占主导。基线值与 20% 阈值
  均未调整。
- **并发扫描的断点续跑一致性**：状态快照曾把「已出队、worker 尚未回填」的
  在途页面写进 `seen_pages`，进程中断后续跑会把这些页面当作已完成永久漏抓。
  快照现在把在途页面从 `seen_pages` 剔除并按原出队顺序放回 `page_queue`
  头部，恢复后重新抓取。
- **`--delay` 在并发 worker 下失效**：多个线程同时读到同一个「上次请求时间」
  而齐发，同域请求间隔语义丢失。`DomainRateLimiter` 改为在锁内预约发送时隙
  （429 退避后同样排队）。真实 HTTP 实测（3 worker）：`--delay 0.08` 时峰值
  并发 1、请求间隔 0.078–0.094s；`--delay 0` 时峰值并发 3。
- **单页落盘/解码异常不再终止整轮扫描**：worker 的目录创建/写盘/解码/解析
  异常按单页失败计入 `page_scan.failed`（与下载阶段的 worker 兜底一致），
  非法 charset 或磁盘错误不会让整个并发扫描崩掉。
- **Markdown 渲染四处缺陷**：直属容器的 `<a>`/`<strong>`/`<em>`/`<code>` 此前
  丢标记（链接退化成纯文本）；`<li><p>文字</p></li>` 会把正文输出两遍；中文
  与 `**`/`` ` `` 交界被强插空格（`包含 **重点** 与`）；容器内 `<hr>` 被吞、
  表格单元格 `|` 未转义会断表格。分隔符改为按「去掉标记后的可见文本」判定，
  行内标记统一走同一套套壳逻辑。
- **报告 config 泄露代理凭据**：`run_report.json` 原样写入 `--proxy`（常含
  `user:pass`）。现在脱敏为 `scheme://***@host:port`，主机/端口保留供审计。
- **报告配置表补齐新开关**：`extract_markdown` / `download_linked_data` /
  `resume_crawl` / `stealth` / `impersonate` / `render_js` 进入 MD/HTML 配置表。
- **`--crawl-pages` 不再把二进制当页面**：PDF/CSV/ZIP 等明确非文档响应
  （以及 `--download-linked-data` 命中的数据文件）不再落成页面、不再做正文/
  Markdown 抽取与离线页；种子 URL 保持旧行为。开启 `--download-linked-data`
  时数据文件只作为资源下载，不再同时进页面队列。
- **报告产物统一原子写**：新增 `app/_fsutil`（`atomic_write_text` /
  `atomic_text_writer`）：同目录唯一 tmp（`mkstemp`）+ `fsync` + `os.replace`，
  `run_report.json/md/html`、清单 JSON **与 CSV**、`summary.txt`、抽取数据与
  离线索引全部改用它；Windows 目标被占用（`PermissionError`）时降级直写，
  中断或磁盘满时旧文件保持完整，不再留下半截 JSON。
- **错误分类补齐 `guard` / `tls`**：安全门禁拦截（`navigation blocked` /
  `[安全拦截]` / 私网目标）与证书/TLS 错误不再混入「其它错误」，报告按类
  汇总时可直接定位处置路径。
- **WebSocket 阻断语义修正**：被门禁拒绝的 WebSocket 不调用
  `connect_to_server()`——握手不会发往目标；同步路径把路由延迟到导航结束后
  统一 `close()`（handler 内 close 会死锁整次导航，导航后则安全），页面能收到
  close 事件而不是永远停在 CONNECTING；异步路径在 handler 内 `await close()`
  （实测安全）。连接异常只记 debug，不中断页面。
- **门禁拦截入账**：子资源 / WebSocket 被 SSRF 门禁拦截后不再只有一条日志——
  `PageScanSummary` 新增 `blocked_assets`，`summary.txt` 与 `run_report.md`
  明示「门禁拦截子资源 N 个」，报告建议区解释原因（跨 host 私网/非 http(s)）
  与处置方式；渲染中途失败也把已拦截项记入报告。
- **原子写补齐**：`save_crawl_state` / `save_config_to_file` 改为 tmp +
  `os.replace`，中断或替换失败时旧状态保持完整（续跑不再可能读到半截 JSON）。
- **依赖安全**：Pillow 升级到 13.0（修复 5 项 CVE）、soupsieve ≥2.10、pip/certifi
  升级；`pip-audit` 对两仓 venv 现为 0 已知漏洞。`visual` extra 的 Pillow 下限同步提升。
- **自动签名采集 E2E 用例真正执行**（`tests/test_e2e_reverse_agent.py`）：
  `full_loop` 与 `hook_capture` 此前在 Windows 上被跳过、且挂着加载期
  捕获的 xfail。现在：Proactor 事件循环 fixture 替代跳过（临时切换、
  测后恢复 Selector 策略）；测试页增加按钮点击触发带签名 fetch，断言
  素材改为「注入后触发」的可捕获请求；`full_loop` 的捕获证据改为历史
  观测中的 hook_count（hook 缓冲步骤间会重置，最终快照不可靠），并以
  `target_params_found["sign"]` 为提取终判。两用例实跑通过
  （14.97s，真实 Camoufox 浏览器）。

- **MCP 证据模型（借鉴 REA 的 evidence / context economy 设计）**：成功结果
  新增 `meta` 信封（`evidence_id` / `evidence_stored` / `evidence_bytes` /
  `elapsed_ms`），结果正文存入进程内 LRU 证据库；`reverse_engineer_url` 在
  `max_text_length` 截断前自存完整结果，其他工具登记本次返回正文。新增
  `inspect_evidence`（按偏移/页长翻页读取）与 `list_evidence`（记录列表 +
  容量统计）两个导航工具，以及 `evidence://records`、`config://server`
  两个资源。超出存储上限或并发淘汰时返回 `evidence_stored=false` 与原因，
  绝不把截断副本冒充完整证据；`reverse_engineer_url` 的截断因此从
  「信息丢失」变为「可恢复」（前提是完整结果未超过存储字节上限）。
- **结论边界显式化**：逆向与渗透类工具结果新增 `limitations` / `unknowns` /
  `coverage`——说明适用边界（浏览器运行时范围、LLM 置信度不等于证明、
  采样范围）、尚未确认的问题（请求了但未找到的参数）、实际覆盖范围
  （步数 / hook 数 / 请求数 / 页面完整性），避免把推测当结论。
- **可恢复错误分类**：错误结果新增 `kind`（`authorization` / `unsafe_target` /
  `dependency_missing` / `provider_unavailable` / `target_rejected` / `timeout` /
  `browser_unavailable` / `invalid_request` / `internal` / `unavailable`）、
  `recovery`（下一步动作）与 `retryable`，由统一分类器生成；超时、依赖缺失等
  处理器异常也会被包装成带恢复建议的结构化错误。
- **compact schema 档位**：`WEB_CRAWLER_MCP_SCHEMA_PROFILE=compact` 时工具定义
  只保留类型 / 必填 / 枚举 / 默认值、去掉长描述（描述压到 240 字符预览），
  显著降低 tools 列表占用的模型上下文；默认 `full` 行为完全不变。
- **`web-crawler-reverse doctor` 环境自检**：报告 Python 与包版本，逐项检查
  `mcp` SDK、LLM 密钥、`curl_cffi`、`camoufox` 模块与浏览器本体、Playwright
  Chromium 二进制、临时目录可写性、schema 档位与证据限额，每项给出修复命令；
  `--json` 输出机器可读结果，只有 `fail` 项返回退出码 1。
- **证据库容量可调**：`WEB_CRAWLER_MCP_EVIDENCE_RECORDS`（默认 16，1–256）与
  `WEB_CRAWLER_MCP_EVIDENCE_BYTES`（默认 32 MiB，1 MiB–1 GiB）；非整数回落默认
  值、越界值收敛到边界，并在 doctor 中告警。
- 新增 `tests/test_mcp_evidence.py`（45 项：id 稳定性 / 淘汰 / 去重 / 翻页 /
  环境限额 / 截断可恢复 / 错误分类 / schema 契约）与 `tests/test_mcp_doctor.py`
  （24 项）。
- **六个 CLI 统一输出体验**：新增互斥的 `--quiet/--verbose/--json`；爬取进度
  包含完成数/总数、速率、失败数与数据量，TTY 原地刷新、非 TTY 节流输出；
  结束摘要结构化展示成功/失败/耗时/数据量，网络/解析/配置/安全错误附下一步建议。
- **Codecov 真实覆盖率接入**：CI 生成并上传 `coverage.xml`，README 改用真实
  Codecov 徽章；文档补充 `CODECOV_TOKEN` 与公开仓库 tokenless 配置步骤。
- **全 CLI 家族 `-V/--version` 版本标志**：`web-crawler`、`crawler-ui`、
  `web-crawler-startproject`、`web-crawler-shell`、`web-crawler-reverse`
  五个入口补齐 POSIX 惯例的版本标志（此前仅 `web-crawler-mcp` 支持），
  输出 `<prog> <version>` 统一格式；报障排障第一步（确认安装版本）不再缺位。
- **`python -m web_crawler` 直跑入口**：无参数打印版本与六个 CLI 入口指引；
  `--version`/`-V` 与 CLI 家族输出一致；不接受子命令（与专门入口职责不重叠），
  未知参数退出码 2。
- **README FAQ 章节**：robots 遵守口径（三源延迟取最大）、JS 渲染三条路径、
  速率限制配置、与 scrapy 的定位差异、Power Mode 使用时机、报障前置步骤。
- `.gitignore` 防御性收录 `.arts/`、`.codeartsdoer/` 本地工具运行时目录
  （此前仅靠全局 gitignore 兜底，其他贡献者机器上可能污染 git status）。
- 新增 `tests/test_version_flags.py`：6 个 CLI 的版本标志回归 +
  `python -m web_crawler` 子进程行为（--version/--help/未知参数）。
- **`llm.get_vision_provider(preferred)`**：视觉调用方专用 provider 协商。
  `preferred` 已支持 vision 时原样返回；否则读环境变量
  `LLM_VISION_API_KEY`（可用 `LLM_VISION_BASE_URL` 覆盖端点）构造
  DeepSeekProvider——与文本 LLM 的 `DEEPSEEK_API_KEY` 分离，视觉调用
  （图片验证码识别）可单独计费/限速。`ReverseAgent` 与 MCP
  `solve_captcha_image` 的 `ImageCaptchaSolver` 构造已接入。
- **App UI 新增「验证码识别」面板**：crawler-ui 本地控制台第三个 tab——
  页面识别（URL → Camoufox → 检测 → 求解 → 结构化结果，后台任务 +
  2.5s 轮询进度）与图片识别（本地图片文本/数学，秒级出结果）双面板，
  识别历史列表。端点：`POST /captcha/run`、`GET /captcha/status`、
  `GET /captcha/jobs`、`POST /captcha/image`（均走 Host 白名单 + 同源
  校验，与既有端点同防护级别）。识别能力从此在产品主界面可达，
  不再只属于 Python API / CLI / MCP。
- **MCP `solve_captcha_image` 工具新增 `math` 参数**：text 模式下开启
  math_mode，数学验证码直接返回算式答案（与 CLI/App UI 同能力）。
- **验证码识别统一入口**：`CaptchaManager.solve_url(url)` 一键式——Camoufox
  （反指纹 Firefox）打开页面 → 自动检测类型 → 路由到对应求解器 → 返回
  结构化结果（type/solved/steps）；detect/solve 路由、image_solver
  （math_mode/bbox 协议/剪影探测器）与拟人输入不再需要调用方自己拼装。
  新增 `CaptchaType.YIDUN`（易盾）：检测器（bg 图/滑块手柄）+ 求解器
  （URL 抓带 alpha 原图→定位→1:1 拟人拖拽→tips 判定；多实例按可见性
  筛选、拖前 scrollIntoView 防视口裁剪）。新增 CLI 入口
  `web-captcha`（`page <url>` 一键式 / `image <path> --math` 本地识别）。
- **`ImageSolverConfig.math_mode`（数学运算验证码）**：2026-11-14 对
  生成器站实测发现缺口——校验方要算式答案而旧实现只回 OCR 碎片（把
  "7*1" 过滤成 "1" 直接交出去）。开启后本地路径允许运算符字符并对
  "a op b" 型算式直接求值；LLM 路径切换为计算提示词直接输出答案数字。
  真图验证：LLM 路径 `7*1=?` → `7` 全对（ground truth 由页面校验确认）。
- **滑块二级探测器：剪影填充异常**（`_detect_silhouette_anomaly`）：
  针对"缺口 = 平色/提亮/变暗填充、内容结构被破坏"的家族（易盾半透明
  提亮、极验平黑洞——ZNCC 内容相关性无信号、此前必败）。件 blob 足印
  亮度 vs 环带亮度的台阶 × 填充平坦度先验，三重门限（score≥50、
  |diff|≥45、峰值显著性≥15，显著性排除半径取一个洞宽）全过才接受。
  阈值由 8 对真图标定：易盾 178（真值 179，1px）、极验 87（真值 89，
  2px）命中，ZNCC 通过家族 6 张分数 19.7~39.7 全部拒绝且无回归。
- **点选 LLM 路径改用外接框协议**：2026-11-14 hCaptcha 真图实测，真实
  照片散点上"裸中心点"误差可达 ±75px 甚至落在错误元素上，而外接框
  3/3 全中（玻璃水壶/马克杯/带吸管饮料，语义标签正确）。提示词改为
  返回 `{"boxes": [...]}`（中心点=点击坐标），旧 `points` 格式保持兼容。
- **reCAPTCHA v2 风控拦截快速显式失败**：Google 官方 demo 实测——风控
  拦截时挑战 iframe 永远不进可视区（spinner 挂起、bframe 停在屏外
  y=-9999），图片挑战流程无从触达。`_solve_recaptcha_v2` 现在检测该
  状态后提前显式失败并记 warning（不再空跑图片挑战等待），新增
  `_recaptcha_challenge_visible`。
- **本地滑块匹配资源上限**：目标站点的验证码图是不可信输入，超大图会让
  ZNCC/剪影两级匹配的计算量失控（CPU 灼烧）。`_match_slider` 现在对
  背景 >400 万像素 / 件 >50 万像素的输入直接拒绝（fail-closed），与
  `_prepare_vision_image` 对 LLM 路径的上限同思路，numpy/纯 Pillow 两
  路径一致。
- **math_mode LLM 答案消毒**：数字过滤用显式 ASCII 集合而非 `isdigit`
  （后者会放过 ² 等上标字符），LLM 偏差输出（标点/文字/提示注入）不会
  透传给调用方。
- **拖拽类挑战类型守卫**：hCaptcha 实测连续派发"拖动右侧线段完成连线"
  新题型（非点选范式），点选求解只会给出错误坐标并烧掉挑战次数。
  `_solve_image_challenge` 读到含"拖动/拖拽/drag"的提示词时显式跳过
  点选求解交人工（`solve_click` 不再被误调）。

### Changed

- **滑块缺口本地匹配 SSD → 掩码 ZNCC**（`ImageCaptchaSolver._match_slider`，
  `_local_slider` 保留为只返回 x 的兼容包装）：旧 SSD 对"缺口被半透明
  黑罩变暗"的真实滑块验证码（SF 顺丰、极验等）系统性失配——拼图件内容
  与变暗后的缺口绝对差极大，反而匹配到背景里亮度相近的其他纹理（2026-11-14
  对 SF-Captcha 在线演示实测 3 张仅 1 张命中）。ZNCC 对线性亮度缩放不变；
  掩码改以 RGBA alpha 为权威（调色板透明 PNG 经 `convert("L")` 会把透明区
  按调色板 RGB 计入，污染掩码）；新增低分门控
  `ImageSolverConfig.slider_min_score`（默认 0.45）——背景与件无相关结构时
  本地路径返回失败并让位给 LLM vision，不再输出自信但错误的坐标；
  `SliderSolution.confidence` 从硬编码 0.7 改为实测 ZNCC 分。修复后对
  5 张 SF 真图本地定位全部正确，浏览器端到端拖动连续两次获得服务器
  判定通过（repCode 0000）。
- **DeepSeekProvider 对 `deepseek-flash` 开启 vision 能力**：2026-11-14 对
  api.deepseek.com/v1 实测，`deepseek-flash` 已原生接受 OpenAI image_url
  消息（旧断言"默认模型不支持 vision"只在 deepseek-vision-* 命名时代
  成立；`deepseek-vision` 现为非法模型名，合法值仅 deepseek-flash /
  deepseek-v4-pro）。`ImageCaptchaSolver` 的 LLM vision 路径因此对默认
  provider 直接可用，点选验证码（solve_click）不再因 provider 判否而
  永远返回 None。

- MCP 成功结果的顶层字段保持向后兼容；新增的 `meta`、`evidence_id`、
  `limitations`、`unknowns`、`coverage` 均为附加字段，旧客户端可忽略。
  错误结果不带 `meta`（只有 `kind` / `recovery` / `retryable`）。
  `inspect_evidence` / `list_evidence` 属于导航工具，不写证据库（避免自我引用）。

### Fixed

- **全宽 canvas 拼图件导致滑窗范围为空（2026-11-14 极验官方 demo 实测）**：
  极验把拼图件画在与背景同宽的全幅 canvas 上，`_match_slider` 以件图宽度
  作滑窗尺寸时 `sw==bw`、滑窗范围为空、本地匹配必然无解。现在件与掩码先
  裁剪到 blob bbox（numpy 与纯 Pillow 两路径一致），滑窗按裁剪件进行、
  行带保持 `[by0..by1]` 对齐（件 canvas 与背景同高叠放），返回 x 折算回
  原始 png 左缘坐标系（widget 移动的是整幅 canvas）。
- **LLM 滑块路径幻觉越界 x 穿透（2026-11-14 易盾真图实测）**：LLM 曾对
  320px 宽的背景回出 x=340（越界 161px），旧解析只拦负值。新增
  `_reject_out_of_bounds`：x 越出背景图宽度视为识别失败返回 None，
  sync/async 两路径一致。
- **极验偏移检测用错元素（官方 demo 实测确认）**：`_geetest_detect_offset`
  旧实现截 `.geetest_slider_button`（66×66 拖拽手柄）当拼图件、
  `.geetest_panel`（控件外壳）当背景，模板匹配对象完全错误。改为
  `.geetest_canvas_bg` + `.geetest_canvas_slice`（真背景与真拼图件）。
- **点选系统提示词不覆盖宫格多选语义**：`_CLICK_SYSTEM_PROMPT` 原文只写
  "按顺序点击"（语序点选），对 hCaptcha/reCAPTCHA 类宫格多选挑战会返回
  空点集；提示词扩为两类题型都支持，并要求坐标落在元素上而非空白处。
- **浏览器工具重定向 SSRF 绕过（失败关闭）**：`page.goto` 会在浏览器内部自动跟随 302，
  而 Camoufox/Juggler 的 `page.route` 只拦截首个请求（实测重定向跳转不进
  handler），公网 URL 可借 302 跳到内网/云元数据，绕过 MCP 的入口 URL 门禁。
  现在导航前用共享 cookie 的 `APIRequestContext`（`max_redirects=0`）逐跳预检
  整条重定向链（每跳过同一 `_check_url`），再导航到已校验链尾。预检结论不可信
  即拒绝：预检异常未完成、无请求上下文、或门禁本身抛错，都不再退化为普通导航。
  `page.route` 守卫继续拦截 JS 主动发起的文档级导航；导航完成后、任务结束与
  Agent 每步观察前复核落点与晚到的拦截（JS 导航的 abort 可能在 `goto` 返回之后
  才发生），被拒目标统一报告为 `unsafe_target`。弹窗（`window.open`）产生的新
  页面不经过 `page.route`（实测可直接访问内网），因此在 `BrowserContext` 层安装
  同一守卫覆盖弹窗。注意分层语义：子框架（iframe）的文档请求被 route 守卫拒绝
  时只阻断请求、不判任务失败；但 iframe 的落点复核（``settle_refusal``）发现
  内网落点仍会判任务失败（事后拒绝，见下文残余风险）。同步与异步导航共用一套判定与入口（`safe_goto_sync` / `safe_goto_async`）。
  **残余风险（缓解，非根治）**：
  1. 预检与浏览器真正连接之间仍存在 DNS 重绑定窗口。curl 路径可用
     `CURLOPT_RESOLVE` 钉扎，Playwright 无等价能力，浏览器路径仅为缓解。
  2. iframe（子框架）的重定向链不经预检，主框架 route 也看不到其后段跳转；
     子框架被拒时只 abort 不判任务失败。落点复核会检查各 iframe 的最终 URL
     （内网落点会使任务失败，且在截图与结果返回之前无法阻止该内网请求已经发出）。
     这是浏览器 route 能力的边界，尚无根治方案。
  3. `Refresh` 头跳转已纳入逐跳预检：解析对齐 WHATWG shared declarative
     refresh steps——`;` / `,` / 空白分隔符、`url=` 关键字可省略（省略时整个
     余部即目标 URL）、引号形式截断于闭合引号；无时间前缀与空目标（原地刷新）
     放行，十进制时长（含前导点 ``.5``）等规范外形式失败关闭拒绝。
     HTML `<meta http-equiv="refresh">` 与脚本跳转未经预检、由 route 守卫拦截：
     Chromium 与 Camoufox 双引擎实测（2026-11-13）二者的后续文档请求均经
     `page.route` 可见，守卫实际拦截得到；其目标自身为 302 链时链后段仍不经
     预检（与主框架同类边界）。
  **验证**：单元与回归测试覆盖失败关闭、晚到拦截、游标语义与 iframe 落点接线；
  独立审查发现的五项已修复并补回归测试——Refresh 逗号/空白分隔与无 `url=`
  关键字形态绕过预检、收尾复核在已关闭页面上抛裸异常、`data:` / `blob:` 子框架
  被落点复核误判、门禁字面量末尾点与 `_ssrf` 判定分叉。Refresh 解析的浏览器
  行为（含无关键字形态会导航）由独立复核以 Chromium 与 Camoufox 双引擎实测确认。
  端到端命中数为上一会话的 Camoufox 实测（仓库内无法复现，未重跑）。
- **MCP 门禁漏放 CGNAT 段（云元数据）**：`_ssrf_gate` 的公网判定只排除标准库的
  `is_private` 等项，而 `is_private` 不覆盖 `100.64.0.0/10`（实测
  `100.100.100.200` 的 `is_private` 与 `is_global` 均为 False），导致
  `http://100.100.100.200/`（阿里云元数据）与 `100.64.0.1` 通过 `_check_url`，
  浏览器导航与 pentest 目标校验均受影响。现与 `_ssrf` 共用同一阻断表
  （`_is_blocked_ip`），字面量、IPv4-mapped 与域名解析结果三种形式一致判定。
  README / SECURITY.md 一直声明默认拒绝 CGNAT，本次使代码与文档对齐。
- **app UI 与 `web-crawler-reverse run` CLI 的逆向 Agent 接入导航门禁**：
  两处入口此前构造 `ReverseAgent` 未传 `url_guard`，浏览器导航完全未经 SSRF
  校验（与 MCP 路径不一致）。现统一接 `power_aware_url_guard()`：http/https
  白名单始终生效；host 校验与 fetcher 入口同一信任模型，
  `WEB_CRAWLER_POWER_MODE=1` 下放行私网目标（localhost 调试不受阻）。MCP
  浏览器工具的严格门禁（不认 Power Mode）保持不变。
- **浏览器 fetcher 导航接入逐跳守卫**：DynamicFetcher / StealthyFetcher /
  CamoufoxFetcher 的 `fetch` / `async_fetch` / `screenshot_tiles`（含异步）此前
  仅入口 URL 校验，`page.goto` 内部跟随的 302 未经校验（与已修复的 MCP 绕过
  同类）。现统一经 `_nav_guard.safe_goto_*`（预检链 + route 守卫 + 落点/iframe
  复核），逐跳判定与入口校验同源（`_nav_check` 复用 `_validate_target`）；
  `UnsafeTargetError` 不再被包装成 `FetchError`。真浏览器端到端
  （`tests/test_e2e_nav_guard.py`，nightly 运行）：302 与 `Refresh` 头跳内网
  在请求发出前拒绝、目标端点零命中。
- **异步路径的同步 DNS 移出事件循环**：route 处理器、异步预检链与 Agent
  每步/收尾复核中的门禁判定（可能含 `getaddrinfo`）改为线程池执行
  （`_nav_guard._agate` / `settle_refusal_async`），不再阻塞 asyncio loop；
  同步路径行为不变。
- **`_tools_reverse` 去掉 getattr 回退**：子 run Agent 直读
  `self.agent.url_guard`（ReverseAgent 恒有该属性），缺失即宿主对象不合法
  直接报错，与「无 fail-open」原则一致。
- **修复资源拦截与导航守卫互斥（route 链 fallback 语义）**：Playwright 按
  「后注册先执行」派发 route 处理器且 `continue_()` 终结整条链，守卫放行
  `continue_()` 会让先注册的 `block_images` / `disable_resources` 静默失效
  （独立审查用真实 Chromium 复现）。现放行路径一律 `fallback()` 交还链上
  更早注册的处理器，真浏览器 E2E 锁定图片零命中；守卫必须在资源拦截器
  之后注册，其后注册并 `continue_()` 文档请求的处理器会绕过守卫（文档已
  声明为禁止）。
- **fetcher 安装 context 级导航守卫**：`window.open` 弹窗不经过 `page.route`，
  六个 fetcher 导航点现同时安装 BrowserContext 层守卫（与 page 级共享拦截
  记录），弹窗导航同样失败关闭。
- **导航宿主契约改为显式报错（去掉 fail-open 回退）**：`ActionExecutor` 的
  导航路径曾用 `getattr` 探测宿主实现，缺失时退化为裸 `page.goto`，会绕过逐跳
  门禁。现为显式契约 stub（未实现即 `NotImplementedError`），导航动作失败关闭。
- **Camoufox 隔离世界导致 Hook 全部失明**：Camoufox 默认在独立 world 执行
  `page.evaluate` / `add_init_script`，页面自身的 `fetch` / XHR 与 window 全局
  都不可见，`capture_network_requests` / `inject_hooks` /
  `reverse_engineer_url` 的 Hook 采集因此长期返回 0 条。现在默认
  `main_world_eval=True`，并对所有注入/读取脚本加 `mw:` 主世界前缀
  （`main_world_script`）；其他引擎把 `mw:` 当作无害的 JS label，行为不变。
  真实 Camoufox 端到端从 0 条恢复为 fetch + XHR 共 2 条。
- **证据降级不再伪装成完整结果**：工具自存的完整结果超出存储上限、或在收尾
  前被并发调用挤出 LRU 时，此前会把截断后的响应登记成「完整证据」；现在返回
  `meta.evidence_stored=false` 并给出 `full_result_exceeds_store_limit` /
  `evidence_evicted`，调用方不会误以为还能翻页取回原文。
- **401/403 不再误判为 provider 故障**：新增 `target_rejected` 错误类型，
  修复建议指向登录态/权限核对，而不是反复重试同一凭证。
- **REPL `evidence` 子命令的非整数参数**：此前 offset/limit 解析失败会跳出
  循环却继续使用未赋值的 `result`，触发 `UnboundLocalError` 并中断 REPL；
  现在提示后继续下一条命令，并补 4 项 REPL 回归测试。
- **`startproject` 模板 heading 空串**：`example.com` 等页面已无 `<h1>`，脚手架
  生成的 `TitleSpider` / `SiteCrawlSpider` 回调产出的 item `heading` 为空串。
  模板改为 `h1` 取不到时回退取 `title`（优雅降级示范，item 永远有可读标题）。
- **`crawler-ui` 参数解析副作用顺序**：`main()` 中 argparse 解析前置到
  `init_db()`/清理逻辑之前，`--version` 快速路径不再触碰数据库。

## [0.9.0] - 2026-10-23

### Added

- **`web-crawler-startproject` 脚手架**（对标 `scrapy startproject`）：一条
  命令生成可跑项目骨架——示例 Spider 两种玩法（基础 `Spider` 跟链 +
  `CrawlSpider` 规则跟随）、`main.py` 以本库构造参数风格组装、
  `feed_output` 落盘演示、3 步上手 README；项目名合法性/目录守卫、
  UTF-8+LF 输出。
- **`web-crawler-shell` 交互式调试**（对标 `scrapy shell`）：`fetch <url>`
  抓取后即时试 `css` / `xpath` / `links`（LinkExtractor）；响应摘要
  （状态/最终 URL/长度/标题）、结果摘要上限 20 条；SSRF 防护人话化、
  抓取失败滞留可重试、EOF/Ctrl+C 优雅退出；命令解析纯函数化。
- 社区基建：issue 模板三件套（bug / feature / config 引导）。

## [0.8.0] - 2026-10-22

### Added

- **PyPI 发行**：发行版名 `stealth-web-crawler`（导入名 `web_crawler`
  不变，`beautifulsoup4`/`bs4` 同款惯例）；`pip install
  stealth-web-crawler` 即装即用，tag 触发的 Trusted Publishing 流水线
  （`pypi.yml`：build → twine check → OIDC 发布）。

### Fixed

0.6.0/0.7.0 新增模块（下载/Feed/Sitemap/Link/Crawl/Validation）的深度审查
修复——3 High / 6 Medium / 2 Low，均经实验复现确认后修复：

- **（High）流式重定向 SSRF 拒绝时池化句柄泄漏**：下载 URL 重定向跳向
  私网/云元数据被 `UnsafeTargetError` 拒绝时，当前跳已借出的会话池句柄
  不归还——每次触发即泄漏一个池句柄。重定向循环补 `try/except` 清理
  （sync/async 双路径）。
- **（High）FeedExportPipeline 同实例二次运行数据静默丢失**：暂停 →
  `run(resume=True)` 恢复场景下第二次抓取的 JSON 快照不落盘（close 幂等
  守卫跨周期不重置）。守卫改为「周期结束」语义，缓冲随周期清空。
- **（High）断点续传不校验 Content-Range 起始偏移**：服务器返回 206 但
  body 起始与本地 `.part` 偏移不符时（错误实现/CDN/恶意服务器），客户端
  错位拼接并原子落盘**损坏文件且无告警**。现解析 `Content-Range: bytes
  <start>-` 并校验，错位/无头一律回退截断重写。
- **（Medium）416 响应无条件删除已完整的 `.part`**：Windows 下
  `os.replace` 被占用重试触发 416 时已下载数据全丢。现识别
  `Content-Range: bytes */N` 且 `N == offset` 的「已完整」语义直接落盘。
- **（Medium）SitemapSpider 递归无深度上限**：链式 sitemapindex（每层
  URL 不同）可无限抓取。新增 `sitemap_max_depth`（默认 10，meta 传递
  深度计数）。
- **（Medium）sitemap 解析展开内部实体（billion laughs DoS）**：XML
  解析器改 `resolve_entities=False`。
- **（Medium）LinkExtractor 默认放行 javascript:/data: 伪协议**：下游
  被当下载失败处理（污染统计 + 无意义重试）。新增 scheme 白名单
  （仅 http/https 与相对链接）。
- **（Medium）dict schema mutable default 跨 item 共享引用**：list/
  dict/set 默认值改深拷贝填充。
- **（Medium）CrawlSpider 回调方法名缺失静默丢弃**：补 warning（每规则
  一次）。
- **（Low）用户显式 `Range` 头在无 `.part` 时被透传**：静默产出部分
  文件。现 `offset == 0` 时剔除用户 Range 头。
- **（Low）写盘阶段本地 OSError 被当网络错误重试**：磁盘满/权限/
  `os.replace` 被占用不再走网络退避重试，包装为 `FetchError`
  （`keep_part=True`）。

### Changed

- `Fetcher.download()` 写盘与网络错误的分层：本地文件系统故障与网络
  瞬时错误分离处理（不重试前者）。
- `tests/test_download.py` 覆盖率补齐：`_download.py` 语句覆盖 **79% →
  100%**（新增 66 个测试：Content-Range 错位矩阵、416 完成语义、写盘
  故障矩阵、async 镜像套件、StreamContext 幂等与异常路径）。
- 对抗性审查方法沉淀：六模块全部「核查无发现」的维度（槽位闭环/
  StreamContext 幂等/取消路径/feed 并发安全论证/SSRF 链路）留有逐行
  证据记录。

## [0.7.0] - 2026-10-22

### Added
- **`Fetcher.download()` / `AsyncFetcher.download()` 流式下载**：断点续传
  （`Range` / 206 / 200 回退，`.part` 临时文件 + 原子替换）、`max_bytes`
  磁盘炸弹上限、`should_abort` 每分块取消回调；流式路径完整复用既有校验链
  ——SSRF host 校验、DNS 钉扎、代理、会话池在下载上全部生效；curl_cffi
  `stream=True` 与 httpx 兜底 × sync/async 四路径矩阵；池化句柄延迟到流关闭
  才归还。CLI 应用层同步改调库实现（净删 ~250 行自建 urllib 管线，下载路径
  白赚安全加固）。
- **`Spider.per_domain_concurrency` 域级并发槽位**：`asyncio.Semaphore`
  表达「同域最多 N 并发」中间档（此前只有延迟制：配延迟即并发降 1）；与
  `per_domain_delay` 镜像对称——多配置命中取最小并发、同域子域共享预算；
  只影响 `stream()` 并发路径。
- **`SitemapSpider`**：sitemap 驱动的爬虫（对标 Scrapy 同名概念）——
  sitemapindex 递归展开、`sitemap_rules` 正则按序分发回调、robots.txt 的
  `Sitemap:` 行自动发现种子（本库对 Scrapy 的扩展）、gzip sitemap 自动
  解压、DupeFilter 防环路。
- **`ValidationPipeline` item 校验管道**：pydantic `BaseModel`（校验 +
  `model_dump` 规范化透传，构造期延迟导入不破懒加载红线）或无依赖 dict
  schema（`type` / `required` / `default` 轻量 DSL）两种形态；校验失败抛
  `DropItem`（消息聚合全部字段与原因），汇入新增的
  `SpiderStats.items_dropped` 计数（`as_dict` 条件导出：丢弃 > 0 才出现
  该键，无丢弃路径输出与旧版逐字一致）。

## [0.6.0] - 2026-10-22

### Added
- **`SessionPool`**：池化 `curl_cffi` 会话并让 TLS 指纹随会话轮换
  （`round_robin` / `random`），带 LIFO 复用、池上限与临时超额、空闲回收、
  连续失败淘汰与预热；`Fetcher(session_pool=...)` 一行接入，DNS 钉扎在池化
  会话上同样生效。
- **`CacheMiddleware`**：GET 响应磁盘缓存中间件，支持 TTL 过期、离线回放、
  可调存储目录与 `max_body_size` 上限；zlib 压缩存储 + 分块解压防 zlib bomb，
  原子写 + 命名隔离防投毒。
- **`AutoThrottle`**：自适应限速，按域跟踪响应延迟 EMA 并换算相邻请求最小
  间隔（对齐 Scrapy `AutoThrottle` 语义）；失败样本放大惩罚倍率、成功对称
  衰减；`Spider(autothrottle=...)` 接入。
- **统一异常体系 `WebCrawlerError` 族**：7 类异常（`WebCrawlerError`（根）、
  `UnsafeTargetError` / `FetchError` / `ParseError` / `ConfigError` /
  `InvalidStateError` / `AIProviderError`），`except WebCrawlerError` 一次
  捕获库自身错误。**兼容式多继承**：每个子类同时继承 `ValueError` 或
  `RuntimeError`，既有 `except ValueError` / `except RuntimeError` 捕获代码
  零破坏。三批共 57 处锚点已接入；`spider.py` 的 `SpiderError` /
  `IgnoreRequest` / `DropItem` 基类化（`SpiderError(WebCrawlerError)`）。
- **`ImageCaptchaSolver`**：独立图片验证码求解器（不依赖浏览器），支持文本
  OCR / 滑块缺口定位 / 点选坐标识别，后端按 `ddddocr` → numpy 模板匹配 →
  LLM Vision 依次降级。
- **`FeedExportPipeline` item 导出**：`Spider(feed_output=...)` 一行把抓取
  结果落盘（`.json` 覆盖快照 / `.jsonl` 逐条追加（断点续爬天然聚合） /
  `.csv` 首条定列），写盘失败绝不连累已抓数据；亦可作为 `ItemPipeline`
  与自定义管道组合。
- **`LinkExtractor` + `CrawlSpider`**：对标 Scrapy 的链接提取与规则跟随
  爬虫——`LinkExtractor` 支持 `allow`/`deny` 正则、域白/黑名单（后缀匹配）、
  `unique` 去重保序与 `canonicalize`（查询参数排序 + 去 fragment）；
  `CrawlSpider.rules` 声明 `Rule(link_extractor, callback, follow)` 即得
  递归遍历，跟随请求自动经基类域过滤 / 去重 / robots 链路。
- **Spider 重试补强**：`retry_http_status` 类属性（默认 `{429, 502, 503,
  504}`）让命中状态的响应走 Spider 层重试（与 `fetcher.retries` 的传输层
  重试两层独立生效）；重试退避加全抖动 jitter（防多实例同步重试风暴）。
- **文档站扩容**：API 参考覆盖全部公共符号（按 8 组分类），新增快速开始
  与进阶指南（Spider 深度 / 隐身与网络 / AI 能力）三页。

### Changed
- **默认模型改为 `deepseek-flash`（DeepSeek-V4.1-Flash）**：`ai/llm.py` 的
  `DEFAULT_MODEL` 由 `deepseek-v4-pro` 改为 `deepseek-flash`，并同步全部默认值
  （`JSAnalyzer.model`、`ReverseMCPServer.__init__`、`mcp/cli.py` 的
  `_make_server` 与 `--model` 默认值）、`DeepSeekProvider.known_models`
  （改为 `("deepseek-flash", "deepseek-v4-pro", "deepseek-vision")`），以及
  README / docs / 文档字符串中的模型名。**模型 ID 大小写敏感**，合法值为小写
  `deepseek-flash` 或 `deepseek-v4-pro`（2026-10-15 真实调用实测返回
  `model = deepseek-flash`）。需要旧行为的用户可显式传
  `model="deepseek-v4-pro"`。
- **sync/async 镜像代码去重（第一批）**：spider 的 run()/stream() 抽出共享
  的 `_bootstrap_queue`/`_schedule_retry`/`_retry_backoff`/`_finalize_state`
  （队列引导、重试入队与退避公式、状态文件收尾双路径同源，消除改一边漏
  一边的分叉风险）；fetcher 抽出 `_advance_redirect` 重定向状态机、
  `_curl_session_kwargs` 会话参数与 `_build_httpx_client` h2 降级构建器
  （重定向循环 sync/async 各 ~30 行镜像收敛为共享推进逻辑）；image_captcha
  的 OCR/滑块/点选三族 LLM 消息构造与后处理抽为共享助手，5 对方法瘦身。
- **reverse_agent.py 拆分**：1801 → 1440 行，纯函数层抽出——
  `ai/_reverse_prompt.py`（think prompt 模板与四类摘要格式化，166 行）、
  `ai/_reverse_support.py`（Observation/Action/ReverseAgentConfig 数据类与
  通用纯助手，398 行）；reverse_agent.py 保留薄 re-export/wrapper 兼容层，
  全部历史导入路径与 patch 目标不变（已逐项核对测试引用）。
- **测试：reverse_agent 单元测试去样板与 sync/async 类合并**：
  `test_reverse_agent_unit.py` 以模块级 autouse fixture + `_track()` 登记
  统一关闭 agent，移除 201 处 `try/finally: agent.close()` 样板；补齐
  12 个此前 async 路径缺失、仅 sync 版有的测试场景后，将 12 对逐字重复的
  sync/async 测试类合并为单类（`_AsyncPageMock` 的自动 AsyncMock 已使两套
  mock 形态行为归一，保留各对断言并集），文件 3800 → 2897 行、净删 49 个
  冗余测试副本，覆盖率不变。
- **大爬取性能：页面 HTML 不再全量驻留内存**：扫描阶段每页 HTML 原先整体
  累积进 `_CrawlContext.page_html` 直到任务结束（万页 × 300KB ≈ 3GB 常驻堆）；
  现改为记录落盘路径与编码（`page_files`），后处理（离线重写/智能抽取/正文
  抽取）逐页从磁盘重读，峰值内存从"全部页面"降为"单页"。
- **大爬取性能：离线 HTML 重写替换表整次构建一次**：新增 `RewriteTable`，
  原 `rewrite_html` 每页都重建 URL→本地路径映射（每行一次 `Path.resolve()`
  文件系统调用），500 页 × 3000 资源 ≈ 150 万次 resolve；现在每资源一次、
  逐页只做字符串替换，后处理从分钟级回到秒级。坏行（saved_path 越界）改为
  跳过并告警，不再中断整轮重写。`rewrite_html` 保持原签名作为单页便捷入口。
- **大爬取性能：待扫队列成员检查 O(1)**：`page_queue`（deque）配套
  `queued_pages` 集合索引，新链接去重不再对队列做线性扫描——万页级爬取
  "越爬越卡"的主因之一。
- **大爬取性能：`--resume-crawl` 状态快照去 O(P²) 写放大**：资源 dict 形态
  增量缓存（`resource_dicts()`，不再每次快照全量 `asdict` 反射深拷贝），
  并叠加 2 秒最小保存间隔（队列耗尽的最终保存不受限）。
- **代理路径连接复用**：app 层 `_get_opener` 按代理 URL 缓存 opener（原实现
  挂代理时每次请求、每次重定向跳都重建）；库级 `Fetcher` 的 httpx 兜底路径
  同样按 proxy 缓存专用客户端，`close()`/`aclose()` 统一释放。
- **下载循环增量等待**：线程池调度从 `FIRST_EXCEPTION` + 全量字典每 0.5 秒
  重挂回调，改为增量 pending 集合 + `FIRST_COMPLETED`（任一完成立即处理，
  大批量下载时主线程不再空转）。
- **Spider `stream()` item 缓冲换 `deque`**：批量排空从 `list.pop(0)` 的
  O(n²) 降为 O(n)。
- **AI 逆向：webpack 模块正则编译缓存**：按 (模板, 别名) 缓存编译结果，
  数千模块的 bundle 不再重复编译数千次。
- **captcha 双模块补日志**：`ai/captcha.py` 与 `ai/image_captcha.py` 的 40 处
  吞错点全部插桩（探测未命中 debug、求解失败 warning），"验证码解不出"
  从此可诊断。
- **LLM：chat/achat 公共逻辑抽纯函数**：`_build_chat_payload` 与
  `_is_retryable_llm_error` 双路径共用，消除重试分类与请求体构造的镜像
  重复（防止 sync/async 行为分叉）。
- **CI 鲁棒性**：全部 9 个 job 加 `timeout-minutes`（默认 6 小时上限改为
  10-40 分钟）；release 工作流补 concurrency 组（防 tag 重推并行跑两个
  release run）；bench 回归检测失败时写入 step summary（保持咨询性质）；
  移除无人消费的 coverage.xml 输出。
- **测试**：后处理容错类 e2e 测试的 6 处 patch 目标从 facade 修正为实际
  读取名字的 `_crawler_post` 模块（模块拆分后原 patch 已失效，测试变空转）。
- **Web UI 实测体验优化**：采集 Tab 更名「网页采集」（原「网页资源采集器」），
  主按钮「开始整理」改为「开始采集」，19 个复选框按「抓取范围 / 下载行为 /
  内容处理」三组归类，并区分「断点续传」（分块续传大文件）与「断点续爬」
  （任务中断恢复）；任务历史状态徽章中文化（与筛选下拉一致）、分页窗口化
  （36 个页码按钮 → `1 2 … 48`）、删除二次确认；停止按钮在页面刷新或轮询
  失败后仍保持可用（任务仍在服务器侧运行）；首次启动提示会下载浏览器组件；
  进程退出时把遗留的 `running` / `paused` 任务标记为 `error`，不再积累
  永远无法结束的僵尸任务。
- **`.gitignore` 移除本机工具目录条目**：该目录改由本机全局忽略规则承担，
  仓库内不再维护。
- **`pre-commit` 的 ruff 对齐到 0.17.1**（原 `v0.16.0`）：与 `pyproject.toml`
  的 `ruff>=0.17.0` 下限一致，避免钩子与 CI 用两个版本跑同一份代码。
- **`Docs` 工作流改为只在 PR 上取消旧运行**：推送 master 触发的 gh-pages 部署
  改为排队而不是互相取消（被中断的部署会留下半成品站点）。
- **依赖地板抬到当前最新**：`cssselect` 1.5.0→1.6.0、`mkdocstrings[python]`
  1.0.6→1.0.8（都在原有 `<2` 区间内）；同时按既有写法给 `pillow` 加了
  `versions: [">=13"]` 的精确 ignore —— 13 是跨大版本、`pyproject.toml` 已钉 `<13`，
  Dependabot 反复尝试推 13 时会在自己的容器里丢 `unknown_error`（2026-10-20 实测），
  挡掉跨大版本不影响 12.x 的安全更新照常提 PR。
- **失败任务给出原因与一键重试**：`tasks` 表新增 `error_message`（含老库
  `ALTER TABLE` 迁移），任务失败时把一句话原因落库（最多 4000 字），
  「任务历史」卡片直接显示在 URL 下方，并出现「重试」按钮。
  新增 `POST /retry?id=<任务id>`：按库里的记录重建参数再跑一次 ——
  配置只取入库白名单（`build_args_from_task`），**不读表单、不含 Cookie**；
  与 `/run` 共用「同一时间只允许一个采集任务」的保护。
- **采集默认改为「下载资源」**：`只生成清单，不下载文件` 原为默认勾选，第一次使用点
  「开始采集」拿不到任何文件，容易误以为工具没干活。现默认不勾（照常下载），
  勾上才只登记清单，并在旁边说明两种模式的差别（#46）。
- **结果表补「保存路径 / 来源页面」两列**：`saved_path` 与 `page_url` 后端本来就
  返回，只是没渲染；同时把清单模式下 `bytes=0` 的「0 B」改成「未下载」（附
  title 说明），不再被当成空文件（#48）。
- **结果弹窗补焦点陷阱**：Tab 原来会跑到背后页面上，键盘与读屏用户会被带离
  上下文；现在在弹窗内循环，焦点不在弹窗内时拉回第一个可聚焦元素。
  顺带把两份内容完全相同、只差格式的步骤调色板合并成 `STEP_COLORS` 一处（#49）。
- **逆向页左栏操作条常驻**：`.reverse-left` 是独立滚动区（`max-height:
  calc(100vh - 200px); overflow-y: auto`），长表单会把「启动 Agent」滚出可视区，
  而中栏空态还写着「点击"启动 Agent"开始任务」—— 用户照着点却找不到按钮。
  现在按钮组包进 `.rev-actions` 常驻左栏底部（`position: sticky; bottom: 0`），
  并给按钮加 `white-space: nowrap` 避免窄栏里被拆成「清空日/志」。
  实测 1440×900 下按钮 y=688（视口 900）常驻可见；移动端左栏没有内部滚动
  （`max-height: none`），按正常页面滚动触达。
- **Web UI 可用性整改（三端实测）**：主操作按钮原在 1928px 长表单底部，
  1440/834/390 三档**首屏都看不见**；现改为 `position: sticky` 操作条，
  进度、状态与按钮常驻，任务结束后按钮自动恢复可用（此前要保持刷新页面才能再跑）。
  顺带修：空状态与等待态给出"下一步点哪里"（含启动文案里那个字面 `\n`）、
  状态与术语中文化（`done | 1/1` → 「已完成 · 资源 1/1 · 页面 1」、
  `listed only` / `Checkpoints` / `headless` 等）、任务历史工具栏由筛选框撑满
  1168px 挤掉「刷新」改为单行、移动端结果弹窗的关闭按钮原本落在屏外
  （right=471）现可见并支持 Esc/点遮罩关闭、状态徽标对比度由 2.78–3.10:1
  提到 5.32–6.03:1（WCAG AA）、补 `:focus-visible` 与页签 tab 语义、
  修 2 个重复 id。

### Fixed
- **SSRF：恢复库级 fetcher 的 DNS 解析复查默认开启**：`Fetcher`/`DynamicFetcher`/
  `StealthyFetcher`/`CamoufoxFetcher` 构造参数 `resolve_hosts` 默认值由 `False`
  恢复为基类声明的安全默认 `True`（与文档"库层默认开启"一致）——原默认下
  攻击者把自己的域名解析到 `169.254.169.254` 即可绕过静态检查直连云元数据，
  无需任何重绑定技巧。可选依赖用户如确需关闭，可显式传 `resolve_hosts=False`。
- **SSRF：非点分 IPv4 字面量归一化**：`is_private_ip` 现识别 inet_aton 兼容
  写法（`2130706433`/`127.1`/`0177.0.0.1`/`0x7f000001`）——Linux glibc 与
  libcurl 会把这些形式解析到对应 IPv4 地址，此前静态检查全部放行。
- **SSRF：httpx 兜底路径连接层 DNS 钉扎（TOCTOU 根治）**：新增
  `fetchers/_pin.py`，发送前自行解析并把 URL host 替换为已逐一校验的 IP，
  配合 httpcore `sni_hostname` 扩展保持 SNI/证书校验仍针对原始主机名——
  门禁校验的地址即连接的地址，check-then-connect 窗口归零。显式/环境代理
  路径自动跳过（解析由代理完成）。curl_cffi 主路径因上游未暴露按请求的
  `CURLOPT_RESOLVE` 暂无法钉扎，维持入口复查 + 短缓存缓解（边界已写入
  SECURITY.md）。
- **SSRF：MCP 浏览器捕获出口过滤**：`capture_network_requests` 对捕获记录
  做二次 host 校验（`_filter_private_egress`，按 host 缓存解析判定）——
  页面自驱动的请求指向非公网目标时记录整体打码并计数上报，不再回传内网
  响应内容；门禁只覆盖初始 URL 的边界已在工具文档与 SECURITY.md 声明。
- **httpx 兜底路径 brotli 解码错误**：仿真默认请求头广告了 `br`，但 httpx
  未装 brotli 包时收到 brotli body 无法解码（实测复现）；现按运行时实际
  可解压的编码收缩 `Accept-Encoding`（curl 路径原生支持不受影响）。
- **种子 URL 被静默丢弃**：`normalize_url` 拒绝不合法/内网种子 URL 时补
  warning 日志（含 Power Mode 提示）——此前只返回空串，日志仅见
  "no resources found"，无从排查。
- **pentest：HeaderChecker 重定向逐跳 SSRF 校验**：安全头检测关闭传输层自动
  重定向，改为手动逐跳跟随并对每跳重做 host 检查（私网/环回/链路本地拒绝），
  防止已授权公网目标 302 到内网/云元数据、把内网响应头带回报告；
  `allow_private_hosts=True` 可显式放行（与 fetcher 同名选项语义一致）。
- **pentest：目标 scheme 白名单**：`pentest_recon` 的 target 解析层拒绝
  `file://`/`ftp://` 等非 http(s) scheme（纵深防御，与 fetcher 入口对齐）。
- **`CurlResolvePinner` 并发竞态**：`entries_for` 原把「LRU 维护」与「快照构造」
  放在两个独立临界区，中间的空隙足以让并发线程把本次 host 淘汰出去 ⇒ 返回的
  快照缺调用方自己的 `CURLOPT_RESOLVE` 条目，SSRF DNS rebinding 的 TOCTOU
  窗口重新打开。改为在单个临界区内完成（A/B 压测：旧实现 6 轮里有 1 轮出现
  55 次快照缺失，修复后 0 次）。
- **异步 reverse agent 的验证码探测全程失效**：`_observe_async` 调的是同步的
  `CaptchaDetector.detect()`，而异步 page 的 `query_selector()` 返回协程，
  随后 `el.get_attribute(...)` 必抛 `AttributeError`，每步 observe 都失败。
  新增 `detect_async` 及四个 `_detect_*_async` 分支（语义与同步版逐条对应）。
- **`robots.txt` 的 `Crawl-delay` 跨 Python 版本不一致**：标准库自 3.13 起把
  「多个同名组」的选择由「首个」改成「末个」（同一份文件 3.12 得 5、3.13 得 9），
  节流值随解释器漂移。改为本模块自行扫描原文判定。
- **Windows 上缓存原子替换的并发共享冲突**：`os.replace` 并发替换同一目标会
  抛 `PermissionError [WinError 5]`，原 5 次≈10 ms 的递增退避在密集争用下会被
  打穿。加模块级 `_REPLACE_LOCK`，只串行化 `os.replace` 这一步（写临时文件仍在
  锁外），CI 的 Windows 矩阵由稳定失败转为通过。
- **Hook 注入失败不再静默**：`context.add_init_script()` 的异常原被
  `except Exception: pass` 完全吞掉，而注入失败的症状与「页面确实没发请求」
  一模一样。改为 `logger.warning` 并补上该模块缺失的模块级 logger；同时在
  `hooks.py` 记录实测限制 —— camoufox（Playwright-Firefox）的 init script
  晚于文档自身脚本生效，只保证捕获安装**之后**发出的请求，两条 e2e 据此标记
  为 `xfail` 并写明原因。

### Removed
- **根目录本地草稿文件（19 个）**：`_dump_*.txt` / `_d_test_*.txt` /
  `_gen_*.py` / `_inspect_funcs.py` / `_map.json` 属本地一次性脚本与导出，
  曾被误提交进仓库；一并加根目录锚定的 `/_*.py`、`/_*.txt`、`/_*.json`、
  `/.tmp_*/` 忽略规则防复发。

## [0.5.1] - 2026-08-28

### Changed
- **四个千行级模块拆分**（内部结构重构，行为零变化）：
  `mcp/server.py` 1805→587 行（工具目录/工具 Mixin/stdio 传输/SSRF 门禁/
  序列化助手各自成模块）、`app/ui.py` 1458→114（状态/runner/HTTP 路由/
  helper）、`app/crawler.py` 1573→612（上下文/扫描/发现/下载/后处理/CLI）、
  `app/crawler_report.py` 1332→100（清单/上下文/Markdown/HTML/抽取）。
  原模块保留全部历史导入路径（re-export），测试断言零改动；补 7 个
  后处理异常兜底分支测试。
- **Dependabot 忽略 playwright >=1.61**：camoufox 0.5.5 依赖
  `playwright<1.61`，组合安装交集为空——忽略规则避免每周产生注定
  失败的升级 PR，待 camoufox 放开依赖后移除。

## [0.5.0] - 2026-08-28

### Added
- **Spider 按域名限速**：`Spider.per_domain_delay = {"域名": 秒数}` 类属性，
  同域相邻请求保证最小间隔（精确/子域后缀匹配，状态按匹配域名记账）；
  同步路径直接补足等待，`stream()` 中该域自动串行化（per-domain 锁）。
- **UI 逆向任务「停止」按钮即时生效**：`ReverseAgentConfig.should_stop`
  协作式中断回调由 UI 构造 agent 时透传（`job.stop_event.is_set`），
  Agent 在每步循环顶部检查，返回 True 立即中断并把结果标记为
  `stopped`——无需再等 Agent 自然结束。


### Removed
- **移除 Codecov 集成**：上传长期因仓库未配置 token 被拒（tokenless
  上传不可用），CI 步骤假成功、徽章显示异常；覆盖率门禁已由
  `--cov-fail-under`（92/97）在 CI 内强制执行，README 徽章改为静态
  覆盖率标签。


### Changed
- **回退 playwright 下限提升**：camoufox 0.5.5 要求 `playwright<1.61`，
  与 `all` extra 的 `>=1.62` 交集为空（两个 Dependabot PR 单独 CI 绿、
  合并后冲突）；约束恢复 `>=1.40,<2`，组合安装由 pip 自动选兼容版本。
- **测试升级为警告即错误的严格模式**：`filterwarnings` 首位设 `error`，
  任何未豁免告警直接判测试失败；修复全部 55 处资源泄漏（`crawler.py`
  提取 `_close_jsonl()`、4 处 ThreadingHTTPServer fixture 补
  `server.server_close()`），新增 37 处 `ResourceWarning` 断言；41 个
  静默告警清零，覆盖率恢复 **100%（minimal-deps）/ 99.95%（full-deps）**。
- **全量可选依赖纳入测试测量**：新增 `test-extras` CI job（安装
  `all+camoufox+captcha`），此前因缺 playwright/curl_cffi 被 skip 的
  123 个测试全部执行——全依赖下 2927 passed、覆盖率 **99.73%**；
  extras job 门禁 97%，标准 job 门禁 92%（`--cov-fail-under` 各设）。
- **修复 ui.py 迁移遗留的 sys.path 污染**：裸 `import db/crawler` 造成
  模块双加载与覆盖率无法归属，改正规绝对导入后 db.py 恢复测量。
- **数据库默认路径改到当前工作目录**：`crawler_data.db` 此前默认写入
  包目录（`src/web_crawler/`），pip 安装到 site-packages 后可能无写
  权限、数据也会随重装丢失；现默认落在启动时的当前工作目录
  （`CRAWLER_DB_PATH` 仍可覆盖）。
- **reverse_agent 完整 async 核心化**：`run()` 改为
  `asyncio.run(arun())` 薄包装（事件循环内调用给出明确报错），删除
  23 个 sync/async 成对方法中的全部 sync 版（`_observe`/`_act`/20 个
  动作方法等），主循环与动作执行只剩 async 单实现，文件 2643 →
  1801 行；128 个 sync 路径测试改写为 async 版（覆盖率 93.85%）。


## [0.4.0] - 2026-08-23

### Added
- **Spider 下载中间件**：`DownloaderMiddleware`（`process_request` 返回
  `Response` 可短路下载、抛 `IgnoreRequest` 丢弃请求；`process_response`
  变换响应），`Spider.middlewares` 类属性声明、按序执行；`IgnoreRequest`
  丢弃计入 `SpiderStats.requests_ignored`（新增统计字段）。
- **Spider item 管道**：`ItemPipeline.process_item` 链式变换/过滤回调产出
  的 item，抛 `DropItem` 或返回 `None` 丢弃；`Spider.item_pipelines` 声明。
  两者均从顶层导出。
- **Spider 失败重试**：`Spider.max_retries`（默认 `0` 保持旧行为）— 下载失败的
  请求按 `0.5 * 2^n` 秒指数退避（上限 8s）重新入队，`Request.retries` 字段
  现在被引擎真实消费；重试耗尽才计入 `requests_failed`。
- **Spider robots.txt 遵守**：`Spider.respect_robots`（默认 `False`）+
  `Spider.user_agent`，对回调产出的请求做 robots 检查（per-host 缓存，
  拉取失败保守视为允许且不再重复外呼）。
- **`DupeFilter` 指纹去重**：Spider 去重从裸 URL 集合升级为
  method + url + body 的 SHA1 指纹（同 URL 不同分页参数不再互相误杀），
  可经 `Spider(dupefilter=...)` 替换为自定义实现；从 `web_crawler` 顶层
  导出。
- **CI 测试矩阵**：test job 扩展为 Ubuntu × Python 3.10–3.14 +
  Windows × 3.12（此前仅 ubuntu/3.12 单点），`fail-fast` 关闭以完整暴露
  兼容性问题；增加 workflow `concurrency` 取消组；release 构建前先跑测试。
- **覆盖率门禁**：`[tool.coverage.report] fail_under = 85`（实测 ~96%，
  门禁值为 CI 各平台波动留余量），`[tool.coverage.run] source` 修正为
  `web_crawler + app`（此前仅 `app`，与 CI 命令行参数不一致）。
- **治理文件**：新增 `CONTRIBUTING.md`、`SECURITY.md`、`CODE_OF_CONDUCT.md`。
- **文档站自动发布**：新增 `.github/workflows/docs.yml`，push master 时
  `mkdocs gh-deploy --strict` 发布到 gh-pages；修正 `mkdocs.yml` 的
  `edit_uri`（`edit/main` → `edit/master`）。
- **自动化配套**：`.pre-commit-config.yaml`（ruff lint + format）与
  `.github/dependabot.yml`（pip + github-actions 周更）。
- **`DynamicFetcher.get` / `async_get` 别名**：与 `Fetcher.get` 动词统一，
  `Spider` / `AIScrapeAgent` 等上层组件不再需要 `hasattr` 探测 fetcher 类型。
- **PEP 561 类型标记**：`src/web_crawler/py.typed` 与 `app/py.typed` 入包
  （`package-data` 登记），下游 mypy 可正常解析本库类型。
- **SQLite 任务历史与结果持久化**（`app/db.py`）：任务/结果双表、线程安全连接、
  WAL 模式，数据库默认位于项目根目录 `crawler_data.db`，可通过
  `CRAWLER_DB_PATH` 环境变量覆盖；进程退出时由 atexit 统一关闭全部连接。
  Web UI 新增历史 Tab 与历史任务面板（`/jobs`、`/reverse/jobs`），可查看
  历史任务状态、分页浏览采集结果并删除任务。
- **`ReverseAgentConfig.should_stop` 回调**：主循环每步检查该回调，返回
  `True` 时立即中断并发出 `agent.stopped` 事件；Web UI「停止」按钮已接线，
  可真正中断正在运行的 Agent。
- **`Fetcher.max_redirects` 参数**（默认 `5`）：限制跟随重定向的最大跳数，
  配合逐跳 scheme 校验防止被重定向引向内网。
- **`Fetcher.ja3_fingerprint` 参数**：替代旧 `ja4_fingerprint`（保留为兼容
  别名，传入时发出 `DeprecationWarning`），透传到 `curl_cffi` 的 `ja3`
  参数做细粒度 TLS 指纹定制。
- **MCP 工具参数校验与输入上限**：所有工具入参按 schema 校验类型/必填/
  枚举，`code` 等字段设 2,000,000 字符上限，非法参数返回明确错误而非
  抛晦涩异常。
- **Web UI `--allow-remote` 参数**：远程/容器绑定（非回环地址）需显式
  开启，控制面无鉴权、仅限可信网络；`Dockerfile` CMD 已启用。

### Changed
- **三套 robots.txt 实现收敛**：`RobotsPolicy` 提取到公共模块
  `web_crawler/robots.py`（附标准库默认拉取 `fetch_robots_text`），
  Spider 与 AIScrapeAgent 共用同一实现；`web_crawler.ai.agent.RobotsPolicy`
  保留 re-export，既有导入路径不变。
- **`app` 包迁入 `src/web_crawler/app/`**：安装时不再向 site-packages 污染
  顶层 `app` 命名空间；entry points、测试、启动脚本引用同步更新
  （`web-crawler` / `crawler-ui` 命令行为不变）。
- **Spider `stream()` 改为持续流式调度**：并发槽位空出即派发队首请求，
  慢请求不再阻塞后续请求的调度（原实现为整批 barrier，一批中最慢的
  请求会拖住整批）；暂停/取消/max_requests 语义保持不变。
- **`app/crawler.py` 巨型 `crawl()`（603 行）拆分**：拆为 `_seed_page_queue`
  / `_restore_state` / `_scan_pages` / `_filter_resources` / `_process_resource`
  / `_run_downloads` / `_post_process` / `_log_crawl_summary` 阶段函数，
  共享状态经 `_CrawlContext` 传递，行为逐行等价（530 个 app 层测试全过）。
- **`reverse_agent` run/arun 重复段合并**：状态重置（`_reset_run_state`）、
  checkpoint 加载（`_load_checkpoint_state`）、结果构造
  （`_merge_final_hook_data` / `_build_run_result`）四段逐行重复的样板
  提取为共享方法；顺带修复 sync `run()` 未重置 `_last_think_prompt` /
  `_last_think_completion` / `_last_llm_usage` 的状态泄漏。
- **全库 docstring/注释统一中文**（约 49 个源文件、600+ 条翻译）：
  消除同文件内 docstring 英文、注释中文的混杂状态；技术术语
  （CSS/HTTP/robots.txt/SSRF/JSON/TLS/JA3/Playwright 等）保留英文。
- **Spider 状态持久化移入 `finally`**：`run()` / `stream()` 的回调异常、
  消费方提前 break 等中断路径不再跳过 `_dump_state`，已排队请求不丢；
  `stream()` 的 `asyncio.gather` 改用 `return_exceptions=True` 后逐个重抛，
  保持"单个回调致命错误中止整个流"的既有语义。
- **全库统一 `ruff format`**：一次性格式化 48 个文件，配套
  `.git-blame-ignore-revs` 缓解 blame 污染；CI 增加
  `ruff format --check`。
- **LLM 调用指数退避重试**：`OpenAICompatibleProvider.chat` / `achat` 对
  429 / 5xx / httpx 传输层错误按 `2^n` 秒退避最多重试 3 次（上限 30s），
  替代原先的一次性调用。
- **Web UI 模板抽离**：`app/ui.py` 内嵌的 ~1400 行 HTML/CSS/JS 抽为
  `app/static/index.html`（package-data 打包携带，运行时读取，缺失时显示
  兜底页）。
- **`app/crawler.py` 巨型文件拆分**：拆分为 `crawler_models.py`（共享数据
  类）/ `crawler_net.py`（网络/解析/工具层）/ `crawler_report.py`（报告/
  格式层），`app.crawler` 保持全部属性兼容。
- **`app/db.py` 连接生命周期修复**：全局连接登记表 +
  `close_thread_connection()` / `close_all_connections()`，消除线程级
  SQLite 连接永不关闭产生的 16 个 `ResourceWarning`；删除死代码
  `finish_task`。
- **dev 依赖上界放宽**：`pytest` 上界 `<9` → `<10`（允许 9.0.3+，
  修复 PYSEC-2026-1845），`pytest-asyncio` 上界 `<1` → `<2`（与
  pytest 9 配套）；Changelog / LICENSE 链接指向默认分支 `master`。
- **依赖下界刷新**（Dependabot）：`httpx>=0.28.1`、`numpy>=2.2.6`、
  `pytest-asyncio>=1.4.0`、`pycryptodome>=3.23.0`、`ddddocr>=1.6.1`，
  CI actions 全量升级（setup-python v7 / codecov-action v7 等）。

### Fixed
- **reverse_agent 崩溃恢复 / 多标签页 / checkpoint 续跑**：主循环统一经
  `self._page` 取当前页并重新绑定恢复后的页面引用，崩溃恢复与
  `new_tab` / `switch_tab` / `close_tab` 不再操作已关闭的旧页；checkpoint
  改用 URL 稳定哈希生成 `task_id`（去掉 `time.time()`），断点续跑真实生效。
- **judge `verified` 严格布尔解析**：仅 `True` / `"true"` / `"1"` 视为通过，
  LLM 输出字符串 `"false"` 不再被 `bool()` 误判为 `True`（`verified` 是任务
  完成判定的唯一安全闸门）。
- **MCP Windows 超时与事件循环**：pentest 超时真实生效
  （`shutdown(wait=False, cancel_futures=True)` + DNS 超时）；SDK 路径
  async handler 经 `asyncio.to_thread` 不阻塞事件循环。
- **Web UI 日志与取消语义**：爬虫日志经自定义 `logging.Handler` 转发到任务
  面板（不再依赖进程级 stdout 重定向）；取消统一返回码 1 且各阶段短路。

### Fixed（测试稳定性）
- **POST 303 重定向测试在 Windows 上的偶发失败**：测试服务器的
  `do_POST` 从不读取请求体，未读数据残留使连接关闭时发 RST 而非 FIN，
  客户端偶发 `WinError 10053`；响应前先读完 `Content-Length` 字节根治。

### Security
- **`file://` SSRF 拦截**：`validate_url_scheme` 在每次抓取入口与每个重定向
  跳转前强制仅放行 http/https（拒绝 `file://` / `ftp://` / `data:` /
  `gopher:`），跨源重定向剥离 `Authorization` 头，`DynamicFetcher` 渲染入口
  同样校验。
- **MCP pentest 授权门禁**：`pentest_recon` 必须显式传
  `authorization_confirmed=true`，并默认拒绝私网/环回/链路本地/云元数据
  地址（`allow_private=true` 可显式放行）。
- **本地 API Origin/CSRF 防护**：Web UI 校验 `Origin`/`Referer` 与请求
  `Host` 同源（`null` Origin 一律拒绝），表单 POST 无法被跨站触发；
  `/open-output` 限定白名单目录，Cookie 不再写入任务配置。
- **`analyze_js` 同源限制**：Agent 服务端拉取脚本仅限同源/白名单域、
  非内网的 http(s) URL（拒绝重定向到内网），并设内容大小上限，防止
  SSRF 与内网响应数据外带。

### Removed
- **`REVIEW-REPORT.md` 移出仓库追踪**：内部审查过程文档不随开源仓库分发
  （本地文件保留，已加入 `.gitignore`）。

## [0.3.0] - 2026-07-29

### Added
- **Image captcha solver** (`web_crawler.ai.image_captcha.ImageCaptchaSolver`):
  recognizes three image-challenge families without requiring a browser —
  text OCR (4–8 char alphanumeric), slider gap localization (Pillow + numpy
  template matching), and click-order coordinate recognition (Vision-LLM).
  Backend fallback chain: local `ddddocr` (optional) → `numpy`/Pillow template
  match → LLM Vision (`gpt-4o` / Claude / Qwen-VL / DeepSeek-vision, negotiated
  via `provider.capabilities.vision`). All three methods exposed in both sync
  and async variants.
- **CaptchaSolver image challenge integration**: `CaptchaSolver` now accepts
  an optional `image_solver` parameter; when injected, `_solve_hcaptcha` /
  `_solve_recaptcha_v2` automatically attempt `_solve_image_challenge`
  (iframe screenshot → Vision-LLM click coordinates → simulated clicks →
  submit) after the regular checkbox+token-wait path fails. `_solve_geetest`
  uses `image_solver.solve_slider` to localize the puzzle gap offset, falling
  back to the legacy random 220–320 px drag when unavailable.
  `CaptchaManager(image_solver=...)` injects the solver into both default and
  custom `CaptchaSolver` instances.
- **ReverseAgentConfig.enable_image_captcha** (default `True`): when enabled,
  `ReverseAgent` constructs an `ImageCaptchaSolver(provider=self.provider)` and
  passes it to `CaptchaManager`, so image challenges are auto-solved in both
  `run` and `arun` loops without code changes.
- **Lightweight pentest toolkit** (`web_crawler.pentest` subpackage, 6 modules):
  pure-Python, dependency-free reconnaissance utilities inspired by PentAGI's
  tool-integration approach (no `nmap` / `sqlmap` / `dirb` external commands).
  - `PortScanner` — TCP connect scan with `ThreadPoolExecutor` concurrency,
    TOP-100 default port list, built-in service-name map (22→ssh, 443→https,
    3306→mysql, 6379→redis, 8080→http-proxy, …).
  - `DirBruter` — directory / file path brute force over a 60+-path default
    wordlist, pluggable extensions, status filter (200/204/301/302/401/403),
    HTML title extraction.
  - `SubdomainEnumerator` — DNS-based enumeration over an 80+-prefix default
    dictionary, concurrent `getaddrinfo` + `gethostbyname_ex` for CNAME chain.
  - `VulnScanner` — rule-based detection for SQL injection (5 payloads +
    `SQL syntax` / `ORA-` / `PG::` / `mysql_fetch` error signatures), XSS
    (3 payloads + reflected-content match), path traversal
    (`../../../etc/passwd` + `root:x:0:0` signature); optional LLM analysis
    when a provider is injected.
  - `HeaderChecker` — 8 security headers (HSTS / CSP / X-Frame-Options /
    X-Content-Type-Options / Referrer-Policy / Permissions-Policy /
    X-XSS-Protection / Set-Cookie flags), 0–16 score, A–F grade.
  - `PentestReport` — aggregates all five results, exposes `summary()` /
    `to_dict()` / `to_json()`. Compliance notice: authorized testing only.
- **MCP `solve_captcha_image` tool**: standalone image captcha recognition
  without a browser. Three modes (`text` / `slider` / `click`); images passed
  as base64 strings; auto-negotiates LLM Vision capability on the configured
  provider.
- **MCP `pentest_recon` tool**: aggregate pentest reconnaissance over a target
  host or URL. Pick any subset of `ports` / `dirs` / `subdomains` / `vulns` /
  `headers` checks; returns the full `PentestReport` dict in one call.
- **CLI `captcha-image` subcommand**: shell entry point for image captcha
  recognition. Reads image files from disk, base64-encodes, dispatches to
  `solve_captcha_image`. `--mode text|slider|click` plus `--image` /
  `--bg` / `--slider` / `--prompt` flags.
- **CLI `pentest` subcommand**: shell entry point for pentest reconnaissance.
  `web-crawler-reverse pentest example.com --checks ports,headers --ports 22,80,443`.
- **Interactive REPL** now lists `captcha-image` and `pentest` commands.
- **101 new tests**: 46 in `tests/test_image_captcha.py` (dataclass defaults,
  base64 conversion, JSON extraction, `llm_vision_available` negotiation,
  sync + async paths for text/slider/click, mock provider for LLM routes,
  local OCR/slider fallback when deps absent), 23 in `tests/test_captcha.py`
  (ImageCaptchaSolver injection into CaptchaSolver/CaptchaManager,
  `_solve_image_challenge` success + all failure paths, `_geetest_detect_offset`
  with mock screenshot), 32 in `tests/test_pentest.py` (all five pentest
  modules, fully mocked, no real network). Test count: 302+ → 400+.
- New `[project.optional-dependencies] captcha` extra (`ddddocr`, `numpy`)
  for users wanting local OCR + accelerated slider template matching;
  `Pillow` already provided by the `visual` extra.

### Changed
- `web_crawler.ai.__init__` lazy export list extended with 4 new symbols
  (`ImageCaptchaSolver`, `ImageSolverConfig`, `SliderSolution`,
  `ClickSolution`).
- `CaptchaSolver.__init__` signature extended with optional
  `image_solver: ImageCaptchaSolver | None = None` (backward-compatible).
- `CaptchaManager.__init__` signature extended with keyword-only
  `image_solver` parameter (backward-compatible).
- `solve_captcha` MCP tool description updated to reflect image-challenge
  auto-solving capability (no schema change).
- README highlights section adds "Image captcha solver" and "Lightweight
  pentest toolkit" entries; architecture tree extended with
  `ai/image_captcha.py` and the `pentest/` subpackage.
- Project version bumped to `0.3.0`. Dependency lower bounds raised to
  reflect tested-compatible baselines: `lxml>=5.2`, `curl_cffi>=0.9`,
  `camoufox[geoip]>=0.4.4`, `ddddocr>=1.5`, `ruff>=0.9`,
  `mkdocstrings[python]>=0.27`. Verified against latest stable releases
  (`curl_cffi 0.15.0`, `camoufox 0.5.4`, `ruff 0.16.0`, `mcp 2.0.0`,
  `pytest 9.1.1`, `mypy 2.3.0`, `lxml 6.1.1`, `numpy 2.5.1`,
  `Pillow 12.3.0`, `playwright 1.61.0`, `pydantic 2.13.4`).

### Removed
- `ai.budget` module (`BudgetTracker` / `TokenBudget` / `BudgetPolicy`) and
  all references in `reverse_agent` / `cli` / `__init__`.
- `ai.vision` module (`VisionObserver`) and all references.
- `.gitlab-ci.yml` (CI migrated to `.github/workflows/ci.yml`).
- `start.bat` (no references; equivalent to the `crawler-ui` entry point).
- `ReverseAgentConfig.budget_total` / `budget_per_step` fields.
- CLI `--budget-total` / `--budget-per-step` arguments.
- `test_ai.py` (2021 lines) split into 11 standalone test files.

## [0.2.2] - 2026-07-28

### Added
- **End-to-end test suite** (`tests/test_e2e_reverse_agent.py`): starts a
  local HTTP server with a real `__sign` encryption page, launches
  `CamoufoxFetcher` + `ReverseAgent` through a full observe→think→act loop
  using a `StubProvider` (no real LLM API key required). Validates Hook
  injection, network capture, and `sign` parameter extraction. Two
  `@pytest.mark.slow` tests auto-skip when Camoufox is absent; a third
  unit test verifies the `StubProvider` reply sequence without a browser.
- **Humanized input trajectory** (`ReverseAgentConfig.humanize_input`,
  default `True`): `click` now `hover`s the selector first, waits a random
  50–200 ms, then clicks; `type` `focus`es the selector, waits 100–300 ms,
  then types with a per-keystroke `delay=30–150 ms`. Both sync and async
  paths; mock objects that reject `delay=` auto-degrade via `TypeError`.
- **Multi-tab management** — 3 new actions: `new_tab` (open + navigate +
  switch active page; registers the original page as `"main"`),
  `switch_tab` (by `name` or `index`; calls `bring_to_front`), `close_tab`
  (closes; falls back to `main` if the active tab was closed). Both sync
  and async paths emit `browser.action` events. LLM prompt extended with
  the three action descriptions.
- **JA4 fingerprint customization** (`Fetcher.ja4_fingerprint` /
  `AsyncFetcher.ja4_fingerprint`): passes a JA3/JA4 TLS extension string
  through to `curl_cffi`'s `ja3` parameter, overriding the `impersonate`
  preset's default TLS fingerprint for fine-grained ClientHello control.
  Silently ignored under the httpx fallback. Both sync and async sessions
  honor the parameter.
- **API documentation site** (`mkdocs.yml` + `docs/`): MkDocs Material +
  mkdocstrings configuration with four pages — `index.md` (home / quick
  start), `architecture.md` (module tree + per-layer responsibilities +
  data flow), `reverse-agent.md` (full agent guide, all actions, all
  config fields), `api-reference.md` (auto-generated API docs for
  `Fetcher`, `Selector`, `ReverseAgent`, `Spider`, LLM providers). New
  `[project.optional-dependencies] docs` extra (`mkdocs`,
  `mkdocs-material`, `mkdocstrings[python]`).
- **Performance regression baseline** (`benchmarks.py`): built-in
  `BASELINE` dict of ms/op thresholds; new `--check-regression` flag
  (CI mode, exits 1 when any benchmark exceeds 1.2× the baseline),
  `--baseline PATH` (compare against a saved JSON baseline),
  `--save-baseline PATH` (persist current results). `check_regression`
  and `save_baseline` / `load_baseline` helpers exposed for programmatic
  use. `tests/test_benchmark_regression.py` smoke-tests the regression
  logic without asserting absolute numbers.
- **Slow test marker** registered in `pyproject.toml`
  (`markers = ["slow: ..."]`); the Camoufox e2e suite is marked
  `@pytest.mark.slow` so CI can deselect it via `-m "not slow"`.
- **16 new tests**: 5 JA4 fingerprint customization, 8 multi-tab
  management, 5 humanized input trajectory (sync + async), plus
  benchmark regression smoke tests. Total test count: 286 → 302+.
- **Browser interaction actions**: `ReverseAgent` now supports 6 real
  Playwright browser actions — `click`, `type`, `scroll`, `press`, `hover`,
  `select_option` — in both sync `run` and async `arun` paths. All actions
  use 10s timeout, auto-screenshot on failure, and emit `browser.action`
  events for UI. LLM prompt extended with action descriptions.
- **ActionGuard** gains 2 new rules: `no-dangerous-click` (blocks clicks on
  删除/delete/logout/退出/withdraw/提现/支付 buttons) and
  `no-selector-injection` (blocks JS injection in CSS selectors).
- **ConfidenceScorer** `_VALID_ACTIONS` extended with 6 browser action types
  and their required-parameter validation.
- **RunRecorder** compile method extended to compile 6 browser actions into
  replay scripts; also fixes a pre-existing indentation bug that prevented
  multi-step paths from generating valid Python.
- **SSE real-time push** (`GET /reverse/stream?id=...`): Server-Sent Events
  endpoint streams `snapshot` / `step` / `final` events to the browser,
  replacing 800ms HTTP polling. Frontend auto-degrades to polling on SSE
  error.
- **MCP progress token**: `reverse_engineer_url` now constructs a progress
  token, subscribes to ReverseAgent's EventBus `step.end` events, and
  actually calls `report_progress` to push progress notifications to MCP
  clients (Cursor / Claude Desktop).
- **Docker deployment**: `Dockerfile` (python:3.12-slim + Firefox ESR +
  Playwright deps), `.dockerignore`, `docker-compose.yml` (port 8765 +
  volume mounts + DEEPSEEK_API_KEY env), `.github/workflows/release.yml`
  (push `v*` tag triggers build + PyPI publish + GitHub Release).
- **`--host` CLI flag** for `app/ui.py` (default 127.0.0.1; use 0.0.0.0 in
  Docker).
- **26 new tests**: browser action execution (sync + async), confidence
  scoring, guard blocking, recorder compilation, Action parsing, prompt
  content. Test count: 260 → 286.
- **Single-model strategy**: `ReverseAgentConfig.budget_total` and
  `budget_per_step` default to `None` (budget disabled by default). UI
  removes "LLM rerank" / "LLM scoring" toggles. `BudgetPolicy.DOWNGRADE`
  documented as no-op under single-model strategy.
- **Screenshot capture** (`ReverseAgent.enable_screenshot`): every observation
  step and every think/act error path now saves a PNG to
  `reverse_screenshots/<task_id>_step<N>[_error].png`. Failures are swallowed
  (empty path returned) so the main loop never crashes on a screenshot error.
  Both sync `run` and async `arun` paths covered; `_screenshots` list and
  `_last_error_screenshot` are exposed in the result dict.
- **CLI `run` subcommand** (`web-crawler-reverse run`): one-shot agent
  execution that bypasses MCP and calls `ReverseAgent.run` directly. Supports
  `--enable-screenshot` / `--no-enable-screenshot`, `--save-script`,
  `--output`, and all budget/guard/checkpoint flags.
- **MCP `reverse_engineer_url`** now returns `budget_summary`,
  `last_confidence`, `checkpoints`, `screenshots`, and `error_screenshot`
  fields so upstream AI clients get full runtime state in one call.
- **Web UI enhancements** (app/ui.py):
  - Historical task list panel (`GET /reverse/jobs`) with click-to-load.
  - Screenshot gallery with click-to-zoom modal (`GET /reverse/screenshot`).
  - Task template buttons (Anti-Content / X-Bogus / _signature / generic).
  - Config import/export (`POST /reverse/config/export`,
    `POST /reverse/config/import`) with field normalization.
  - Clear-runtime-data button (`POST /reverse/clear`).
  - Adaptive polling: 800 ms while running, 3 s when idle.
  - Statistics cards (steps, avg step time, token rate, hook count, param
    hit rate).
  - Incremental event query (`GET /reverse/events?since=TS`).
  - Script download with Content-Disposition (`GET /reverse/script`).
  - `ReverseJobState` extended with `screenshots`, `error_screenshot`,
    `step_durations`, `events_since()`, `clear_runtime()`, `job_summary()`.
- **10 new tests**: screenshot success/disabled/error/failure/none-page/async
  (mock page.screenshot), CLI run arg parsing, defaults, mocked execution,
  save-script-to-file.
- **JS reverse-engineering agent** (`web_crawler.ai.reverse_agent.ReverseAgent`):
  Camoufox-driven browser observe→think→act loop（由大模型驱动）。
  Injects JS hooks (fetch / XHR / cookie / `crypto.subtle` / webpack / console),
  captures network traffic, splits webpack bundles, then asks the LLM to
  deobfuscate and reimplement signing algorithms in Python.
- **JS Hook library** (`web_crawler.ai.hooks.HookLibrary`) with 6 hooks and a
  combined-script generator; `collect_hook_data` sync/async helpers.
- **JSAnalyzer** (`web_crawler.ai.analyzer`) — webpack module extraction,
  signing-flow tracing, AI deobfuscation and algorithm reimplementation.
- **CaptchaManager** (`web_crawler.ai.captcha`) — detects Turnstile / hCaptcha /
  reCAPTCHA v2&v3 / 极验 GeeTest; only simulates normal user interaction (入口
  click / token-wait / humanized drag). Image challenges hand off to human.
- **CamoufoxFetcher** (`web_crawler.fetchers.camoufox`) — fingerprint-resistant
  Firefox via Camoufox + Playwright, with hook-injection and network-capture
  helpers.
- **MCP server** (`web_crawler.mcp.server.ReverseMCPServer`) — exposes 9 tools
  over JSON-RPC/stdio for AI clients (Claude Desktop / Cursor). Falls back to a
  manual stdio implementation when the `mcp` SDK is missing.
- **CLI** (`web-crawler-reverse`) with 10 subcommands plus an interactive REPL.
- New `[project.optional-dependencies]`: `camoufox`, `mcp`.
- New entry points: `web-crawler-mcp`, `web-crawler-reverse`.
- **Mainstream-agent alignment modules** (browser-use / Skyvern / PentAGI
  feature parity), all individually toggleable via `ReverseAgentConfig`:
  - `web_crawler.ai.dom_pruner.DomPruner` — DOM focus pruning (rule + LLM
    rerank, ≈80% token cut, Skyvern/browser-use style).
  - `web_crawler.ai.checkpoint.CheckpointManager` — step-end state
    persisted; resume after crash or interrupt (`CheckpointStore` keeps the
    last N snapshots, atomic writes).
  - `web_crawler.ai.budget.BudgetTracker` — per-step / per-call / global
    token caps with COMPRESS / DOWNGRADE / STOP policies; raises
    `BudgetExceeded` when hard-stop is configured.
  - `web_crawler.ai.confidence.ConfidenceScorer` — rule + LLM dual-path
    scoring; low-confidence actions trigger fallback.
  - `web_crawler.ai.guardrails.ActionGuard` — domain whitelist, blocks
    localhost / non-HTTPS / cross-origin / dangerous scripts; supports
    custom `GuardrailRule` and CONFIRM callbacks.
  - `ReverseAgent` now wires DomPruner / Checkpoint / Budget / Confidence /
    Guard into both sync `run` and async `arun` loops; `ContextCompressor`
    gains `force_compress` / `force_compress_async` for budget-driven compaction.

### Changed
- `_FakeBrowserPage` / `_FakeAsyncBrowserPage` test mocks extended with
  `goto` / `bring_to_front` / `close` / `on` methods to support the new
  multi-tab and humanize tests.
- `Fetcher` docstring updated to mention `ja4_fingerprint`.
- README adds "Multi-tab management & humanized input", "JA4 fingerprint
  customization", and "Documentation" sections; `--check-regression`
  flag documented under Development.
- `.gitlab-ci.yml` adds a `bench` stage (runs
  `python benchmarks.py --check-regression`) and a `docs` stage (runs
  `mkdocs build --strict`); `test` stage now runs
  `pytest -m "not slow"` to skip the Camoufox e2e suite.
- `pyproject.toml` `[tool.setuptools.packages.find]` extended to include
  `app` package.
- Web UI right panel replaced "Token budget" ring with "Task statistics"
  card (steps / avg step time / elapsed / hook count / network count).
- `app/ui.py` polling logic refactored: `pollReverse` split into
  `updateReverseUI` (reusable by SSE) + `appendReverseEvent` (incremental).
- `pyproject.toml`: bumped `[tool.mypy].python_version` to `"3.12"` (modern
  stubs like numpy 2.5 use PEP 695 `type` statements). `requires-python` still
  `>=3.10`; runtime compat is verified by the test suite.
- Removed `requirements.txt` / `requirements-dev.txt` — install via
  `pip install -e ".[dev]"` (or `.[mcp,dev]`, `.[all,dev]`). CI updated.
- README: refreshed architecture tree, added a "Mainstream-agent alignment"
  capability matrix, documented all installation extras.
- `web_crawler.ai.__init__` now lazily exports 15 alignment symbols
  (`DomPruner`, `PrunedDom`, `Checkpoint`, `CheckpointManager`,
  `CheckpointStore`, `BudgetTracker`, `TokenBudget`, `BudgetPolicy`,
  `BudgetExceeded`, `ConfidenceScorer`, `ConfidenceResult`, `ActionGuard`,
  `GuardrailResult`, `GuardrailAction`, `GuardrailRule`).
- **Single-model strategy**: `ReverseAgent` and every sub-component
  (Planner / Actor / Judge / DomPruner / ConfidenceScorer / JSAnalyzer)
  share the same `DeepSeekProvider(model="deepseek-v4-pro")` instance.
  The Web UI no longer exposes "LLM rerank" / "LLM scoring" toggles (they
  would imply a second model and contradict the single-model policy).
  `BudgetPolicy.DOWNGRADE` is documented as a no-op under this strategy;
  use `COMPRESS` (default) or `STOP` for budget overruns.

### Removed
- Web UI "Token budget" panel, budget fieldset, budget JS update logic,
  `ReverseJobState.budget_*` fields, budget event handlers.

## [0.2.1] — 2026-07-12

### Fixed
- UI: `rewrite_html` now has its own checkbox (was incorrectly wired to `strip_overlays`)
- `app/crawler.py`: `print()` → `_log.error()` for header parse errors
- `app/ui.py`: startup messages now use `logging` instead of `print()`

### Changed
- `playwright` and `curl_cffi` moved to `[project.optional-dependencies] all` — no longer forced dependencies
- Added `[project.scripts]` entry points: `web-crawler` and `crawler-ui`
- Updated LICENSE copyright to `xiaomaozjj666`
- Expanded `.gitignore` to cover runtime-generated files

## [0.2.0] — 2026-06-27

### Added
- **Lazy imports**: `import web_crawler` no longer forces `playwright` or
  `curl_cffi` to load. Public symbols are resolved via `__getattr__` on first
  access (Scrapling-style), so parser-only users pay no optional-dependency
  import cost.
- **`AsyncFetcher`** — a dedicated async-only fetcher class (Scrapling
  `AsyncFetcher` parity). Shares all config/retry/stealth logic with `Fetcher`
  but exposes only async methods (`get`/`post`/`request` are coroutines); no
  sync session is ever created.
- **Adaptive public API on `Selector`**:
  - `save(element, identifier)` — explicitly persist a fingerprint.
  - `retrieve(identifier)` — fetch a stored fingerprint record.
  - `relocate(element, threshold=)` — manually relocate an element by
    structural similarity against the current document.
- **DOM traversal** (Scrapling parity): `siblings`, `next`, `previous`,
  `path` (root-to-self ancestor chain).
- **Selector methods** (Scrapling parity): `find_by_regex`, `re`, `re_first`,
  `get_all_text`, `prettify`.
- **`ResultList` batch helpers** (Scrapling `Selectors` parity): `get`,
  `getall`, `css`, `xpath` (batch), `.length`, slice-safe typing, and
  property-style `.first` / `.last`.
- **Backward-compat aliases**: `Adaptor = Selector`, `Adaptors = Selectors`.
- **PEP 561**: `py.typed` marker shipped with the package.
- `pyproject.toml` metadata aligned with Scrapling: full `classifiers`,
  `keywords`, `authors`, `[project.urls]`.
- `CHANGELOG.md` introduced.

### Changed
- `Fetcher` backend imports (`curl_cffi`, `httpx`) are now deferred to session
  construction time instead of module import time.
- `first` / `last` on `ResultList` changed from callables to properties
  (Scrapling `Selectors.first` / `.last` parity). `css_first` / `xpath_first`
  still accept a `default` argument.
- `fetchers/__init__.py` lazily imports `DynamicFetcher` / `StealthyFetcher`
  (Playwright) so `from web_crawler.fetchers import Fetcher` stays cheap.

## [0.1.0] — initial release

- Adaptive `Selector` over `lxml` with fingerprinting + similarity relocation.
- `Fetcher` (curl_cffi TLS stealth, httpx fallback), `DynamicFetcher`
  (Playwright), `StealthyFetcher` (anti-bot / Cloudflare).
- `ProxyPool` with round-robin/random rotation and cooldown.
- `Spider` framework with callback dispatch, priority scheduling, dedup,
  domain filtering, and JSON pause/resume.
- Unified `Response` with `.css()` / `.xpath()` / `.json()` helpers.
