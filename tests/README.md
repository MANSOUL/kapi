# 回归测试

2026-11-27 重建：原来 `/tmp/test_reminders.py`（37 项）、
`/tmp/test_reminder_fixes.py`（46 项）、`/tmp/test_files.py`（29 项）
都在一次 VM 更换里丢了（`/tmp` 是易失的）。本目录按 VERIFY.md
的用例清单重建，不凭记忆编用例；凡是 VERIFY.md 没逐条写清的，
下面“对账”一节逐条说明。

## 怎么跑

```bash
cd ~/workspace/multi-tenant-agent
~/workspace/tools/mtvenv/bin/python -m unittest discover -s tests -t .
```

只用标准库 unittest（venv 里没有 pytest，不新装依赖）；不联网、
不用真实 LLM key（e2e 用剧本假模型替掉 `ChatOpenAI`）、不用真 Docker。

## 测试数据规则

- 每个测试用 `tests/helpers.py` 的 `fresh_tenant_data()` 拿一个全新
  的临时 DATA_DIR，跑完自动删掉，**绝不碰项目 `data/`**。
- 唯一例外：调度器线程测试（`test_reminder_tools.py` 的
  `TestSchedulerThread`）用包默认的临时 DATA_DIR，因为它起的守护
  线程在测试方法返回后还在跑；它只扫一个别的测试都不会用的
  `sched-tenant` 租户，见该测试的说明。
- `tests/__init__.py` 在 import  agent/gateway 之前先把环境变量定死：
  `TENANT_ID=demo`、测试密钥、假 `LLM_API_KEY`、`DATA_DIR` 强制指向
  临时目录。

## 覆盖（共 409 项，全过）

| 文件 | 项数 | 覆盖 |
|---|---|---|
| `unit/test_reminder_parsing.py` | 33 | 新解析 11 + 新抽取 6 + 旧解析 10 + 旧抽取 6（抽取断言改读文件） |
| `unit/test_reminder_rules.py` | 11 | 顺延/核对 6（规则断言搬进 reminder 技能文件）+ 例子/记忆 3 + TOOLS_DOC 5 原语与技能摘要 1 + grounding 1 |
| `unit/test_event_log.py` | 5 | P0 事件日志：截断归档不删行、二次加载不重复归档、摘要路径、返回结构、归档行可查 |
| `unit/test_loop.py` | 24 | P3：路由 3 + 循环驱动 6 + 配置 2（默认 max_tool_rounds 改为 5）+ run_graph 2 + 权限 6（原语名）+ 防线 4 + 密钥隔离 1 |
| `unit/test_permissions.py` | 11 | P7 原语权限：write/edit 工作区内外 7 + exec 沙箱 1 + 未知工具 deny 1 + 旧工具名 deny 1 + read/fetch/exec allow 1 |
| `unit/test_primitives.py` | 16 | P7 新增：read 翻页/缺失 2 + write 覆盖 1 + edit 成功/0 命中/多命中/缺失 4 + exec 真 shell 4 + fetch 假 urlopen/超时/拒绝 5 |
| `unit/test_skills.py` | 16 | P7 新增：load_skill 3 + match_skills 6 + 摘要/全文块 3 + build_system_prompt 按需注入 4（P8：技能数断言 4→8，摘要行数断言 4→8） |
| `unit/test_vendor_skills.py` | 25 | P8 新增：frontmatter 解析 6 + vendor 触发（中英）7 + vendor 文件存在 4 + 注入块/Kapi 环境说明 6 + build_system_prompt 注入 vendor 2 |
| `unit/test_file_state.py` | 18 | P7 新增：facts 文件 4 + todos 文件 4 + reminders 文件 6 + 迁移幂等/保留备份/跳过已有文件 3 + 手写重复行纠正 1 |
| `unit/test_audit.py` | 5 | P7 新增：工具调用落盘 1 + 拒绝落盘 1 + ask 拒绝落盘 1 + 内存与落盘一致 1 + 空租户不落盘 1 |
| `unit/test_dedupe.py` | 5 | 去重：build_system_prompt 2 + messages_cover_history 1 + e2e 两轮 2（假模型改走 read/write 原语） |
| `unit/test_frontend.py` | 9 | 前端页面与协议 |
| `unit/test_postgres_wiring.py` | 10 | Postgres 接线 |
| `unit/test_streaming.py` | 14 | 流式事件 |
| `unit/test_usage.py` | 13 | 用量与计价 |
| `integration/test_reminder_tools.py` | 33 | 服务 8 + 附加 3 + Bug 4 8 + 旧服务 7 + 旧调度 6 + 调度器线程 1（工具数断言改为 5 原语；pending_notifications 断言改为等价覆盖） |
| `integration/test_reminder_dedup.py` | 6 | P3 bug 2 去重：重复设/±5 分钟内/10 分钟外/不同内容/不同租户/抽取路径（改走服务/文件层） |
| `integration/test_session.py` | 10 | P3 会话：创建/恢复/fork/归档/只读/默认会话/指定会话 + 图复用 3 |
| `integration/test_metering_turns.py` | 11 | P3 计量 4 + Turn 2 + 用量汇总接线 3 + 注入标注进系统提示 2 |
| `integration/test_files.py` | 29 | agent /files/ 19 + 网关 10 |
| `integration/test_transport.py` | 21 | P1 传输层：路由/错误码结构/静态页/事件/健康/指标/网关（见下） |
| `integration/test_gateway.py` | 23 | P2 网关拆分：auth token 5 + proxy 透传 2 + digest 比对 3 + control 租户操作 10 + 管理 API 3 |
| `integration/test_browser_isolation.py` | 20 | P4 浏览器隔离（import 改成 fetch_page_impl，其余不动） |
| `integration/test_postgres_store.py` | 27 | Postgres 仓储 |
| `integration/test_streaming_server.py` | 4 | 流式服务端 |
| `e2e/test_reminder_dialogue.py` | 8 | 原对话 5 步 + P3 bug 1 澄清直接设 2 步 + 无待澄清时走模型 1 步（剧本模型改走 read/write 原语） |
| `e2e/test_checkpointer.py` | 2 | 同会话引用上一轮工具结果 + 换会话隔离（假模型改走 read/write 原语） |

P7（2026-11-30）测试重写，总数 324 → 384（+60）：
16 个业务工具撤下，只剩 5 个原语（read / write / edit / exec / fetch），
facts / todos / reminders 从 SQLite 搬到租户工作区 memory/ 文件，
提醒/待办/记忆/做网页的能力由 skills/ 四个技能文件按需提供，
pending_notifications 表不再写（due 状态直接长在提醒行上）。
改动只在 tests/：helpers 的 reminder_rows 改读文件状态并新增
facts_rows / todos_rows；原语、技能、文件状态、审计各新增一个测试文件
（16 + 16 + 18 + 5 = 55 项）；权限测试 +4（edit 路径判定与旧工具名
deny）、规则测试 +1（grounding 断言）；其余文件只换调用层与断言目标，
项数不变。被删断言的去向见各测试文件的注释与本文件末尾的“P7 废弃断言”
一节。

P8（2026-11-30）引入 vendor 文档技能，总数 384 → 409（+25）：
Anthropic 官方 pdf/docx/xlsx/pptx 原样 vendored 到 skills/vendor/，
loader 兼容标准 SKILL.md（标准库解析 frontmatter，不引 PyYAML），
触发词 = 后缀/中文子串 + 英文单词边界匹配（防 "word" 误命中
"password"），注入 vendor 全文时前面加 Kapi 环境说明。
新增 `unit/test_vendor_skills.py` 25 项（frontmatter 6 + 触发 7 +
文件存在 4 + 注入块 6 + 系统提示注入 2）；`test_skills.py` 只改两处
锁死技能数的断言（4→8）。自家 4 技能的触发、摘要、注入行为不变，
由原测试 + 新文件里的 `test_builtin_triggers_unaffected` 共同锁死。

P0（2026-11-27）新增 `unit/test_event_log.py` 5 项，总数 110 → 115。
P1（2026-11-27）新增 `integration/test_transport.py` 21 项，总数 115 → 136：
路由与静态页 3 项（`/` 返回 chat.html 文件字节、两处 HTML 文件内容与原内嵌
字符串一致）、健康与指标 3 项（health 内容不变、metrics 文本格式、请求计数
+1）、统一错误码 7 项（401/404/403/400/400-JSON/500 的 `{"error": {...}}`
结构）、事件 5 项（tool_call、reminder_delivered、空数组、collect_events
顺序与空结果）、错误码包 1 项、网关 2 项（`/` 返回 login.html 文件内容、
_proxy 未登录 401 结构）。
另注意：P1 后 e2e 的假模型贴在 `model.client.ChatOpenAI` 上
（原来贴在 `agent.graph.ChatOpenAI`，模型创建已收进 model 层）。

P2（2026-11-27）新增 `integration/test_gateway.py` 23 项，总数 136 → 159：
auth token 校验 5 项（签发/校验往返、过期拒绝、篡改拒绝、cookie、
Bearer）、proxy 透传 2 项（html/png 的 Content-Type 原样透传）、
digest 比对 3 项（相同不重建、不同重建、docker 不可用时 fail-open
登录照样成功且不删容器）、control 租户操作 10 项（开通指定密码/
生成密码/重复拒绝/id 不合法拒绝、删除须显式确认/确认后停容器删容器
删卷、改密码/改不存在的租户、配额、用量汇总空统计）、管理 API 3 项
（缺 token 401、错 token 401、对 token 列出/开通/删除流程、
未配 GATEWAY_ADMIN_TOKEN 时拒绝服务不启动监听）。
P2 同时把 `gateway/gateway.py` 拆成 `gateway/{main,edge,infra,control}`，
`test_files.py` 与 `test_transport.py` 里 `import gateway.gateway` 的
两行改成 `import gateway.main`（只改 import 路径，其余不动；main.py
把 Handler / token_from / ensure_tenant_container 等名字重新导出，
原有断言不用改）。

P3（2026-11-27）新增 53 项，总数 159 → 212：
`unit/test_loop.py` 23 项（路由判断 3 + 纯循环驱动 6：多轮正常、
到上限强制收尾、超时不挂死、钩子被调用、beforeToolCall 拦截、
模型闪断重试 + 配置 2 + run_graph 2：递归上限透传、超时 +
权限 5：deny 未知工具、ask 写文件记审计拒绝、ask 跑命令拒绝、
allow 放行、必填参数缺失 + 防线 4：中文忽略指令命中、假装命中、
正常聊天不误报、标注含规则名 + 密钥隔离 1：六个目录无 key 读取）；
`integration/test_reminder_dedup.py` 6 项（bug 2，见上表）；
`integration/test_session.py` 10 项（会话 7 + 图复用 3）；
`integration/test_metering_turns.py` 11 项（计量 4 + Turn 2 +
用量汇总接线 3 + 注入标注进系统提示 2）；
`e2e/test_reminder_dialogue.py` +3 项（bug 1 澄清直接设 2 项，
用 BuggyConfirmLLM 模拟“答完上下午又问确认”的旧模型行为；
无待澄清请求时裸“晚上”走模型 1 项，锁 fail-closed 语义）。
P3 没有删测试、没有改任何现有测试的断言；唯一动过的现有测试文件
是 `e2e/test_reminder_dialogue.py`（只追加新类和新用例，原 5 项
原样不动）。另注意：P3 后图实例按会话复用，`ChatService` 取盐值
必须每次从 `model.client` 模块上现读 `ChatOpenAI` 再取 id——
from-import 抓到的名字是旧引用，测试换假模型时盐值不变会导致
旧图被误复用（本阶段实测踩过：e2e 后两项在全量跑时失败、单独跑
通过，就是这个原因）。

## 对账：总数怎么对上 VERIFY.md

- **修复 46 项**：VERIFY.md 逐条列出 41 项（解析 11 + 抽取 6 + 工具 8 +
  顺延/核对 5 + Bug 4 8 + 例子/记忆 3）。另有 5 项是 VERIFY.md
  修复一节的改动文字里明确写了的行为，逐条有出处，不是新编的：
  update_reminder 改完旧通知作废、list_reminders 状态显示中文、
  add_reminder 返回含今天/明天、TOOLS_DOC 增加 update_reminder，
  以及“系统提示含核对规则与顺延规则”拆成核对、顺延 2 个断言。
  41 + 5 = 46。
- **文件 29 项**：VERIFY.md 逐条列出 27 项（agent 17 + 网关 10）。
  另有 2 项按 `_serve_file` 的白名单逻辑补的：css 的 Content-Type
  是 `text/css`、非白名单后缀（如 `.exe`）403。
- **旧套件 37 项**：逐条重建 30 项（解析 10 + 抽取 6 + 工具 7 +
  调度 6 + 线程 1）。其余 7 项见下节。
- **e2e 5 项**：VERIFY.md 修复一节“仍需服务器实测”的原对话 5 步，
  在本机 stub 能测的部分。

## 没法重建 / 已不适用的用例（逐条）

1. 旧抽取“裸 8 点提醒 → due_at 留空落盘”：Bug 5 已改成不落盘，
   对应 VERIFY.md 修复一节 Bug 5。现行测试是
   `test_bare_8_not_saved`（不落盘、进歧义列表）。
2. 旧抽取返回值精确字典比对（全 0）：新返回多了 `ambiguous_reminders`
   键，旧断言按新行为必然失败，对应 VERIFY.md 修复一节末尾
   “旧测试复跑 4 失败”里的第二条。现行测试按新返回值断言。
3. 旧 `list_reminders` 里有歧义那条：歧义不落盘，列表里没有，
   对应同一处复跑记录的第四条。现行测试是
   `test_list_reminders_has_no_ambiguous_row`。
4. 旧抽取“提醒我早上 8 点喝水”与新抽取重复：只保留一份
   （`test_morning_8`）。另注意现行行为：带空格的
   “提醒我早上 8 点喝水”抽取后内容是“早上 8 点喝水”而不是“喝水”
   （时间词剥离正则不认“早上”和数字之间的空格），测试里只断言
   时间和条数，不对内容断言，见 `test_reminder_parsing.py` 的注释。
5. 旧套件总数 37 项，但 VERIFY.md 逐条只列出 32 项
   （10+8+7+6+1），其余 5 项没有逐条展开，无法逐条对应重建；
   上面 1–4 条占了其中 2 项（裸 8 点留空、早上 8 点重复），
   剩下 3 项没有文字可依，不硬凑。

## e2e 的断言边界

假模型（`ScriptedLLM`）只按剧本回应，测试只断言工具调用链和落盘
结果（问没问上下午、行里的时间对不对、重设是不是只改不新增），
**不硬断言模型原话**。“设完不反问明天”“歧义只问一次”这类措辞是
模型行为，假模型测不出来，对应的规则由 `test_reminder_rules.py`
的提示词断言覆盖（核对规则、顺延规则、只问一次）。不要为了凑数
写假通过的断言。

## P7 废弃断言（逐条）

P7 撤掉的东西，测试里对应的断言没有静默删除，去向如下：

1. `test_tool_count_is_16`（工具数是 16）→ 改成
   `test_tool_count_is_5_primitives`：工具数仍被锁死，只是从 16 改成
   5，且名字恰好是 read / write / edit / exec / fetch。
2. 断言 `pending_notifications` 表的 5 个测试 → 该表不再写，等价覆盖：
   - `test_due_writes_pending_notification` → `test_due_appears_once_in_context`：
     到点提醒经 assemble_context 只出现一次（重复扫描也不多出一条）。
   - `test_repeat_scheduling_no_duplicate_notification` → 同名测试改断言
     上下文待送达只有 1 条、文件里只有 1 行。
   - `test_8_repeat_check_no_new_notification_third_round_empty` → 同名测试
     改断言送达后行已是 notified、再扫描不翻回 due、不新增行。
   - `test_update_invalidates_old_notification` → 同名测试改断言改时间后
     旧 due 行翻回 pending、旧时间不再经 assemble_context 冒出来。
   - `test_scheduler_thread_picks_up_due` → 同名测试改断言文件行翻成 due。
3. `test_tools_doc_lists_update_reminder`（TOOLS_DOC 含 update_reminder）
   → 废弃，无直接等价物：update_reminder 已撤下，其能力由 reminder
   技能 + edit 原语提供；等价覆盖是 `test_tools_doc_lists_primitives_and_skills`
   （TOOLS_DOC 列 5 个原语 + 4 行技能摘要，且明确不含 update_reminder /
   add_reminder）。
4. `test_tools_doc_marks_examples`（TOOLS_DOC 含“只是格式示例”）→ 断言
   对象改成 SYSTEM_PROMPT（`test_system_prompt_marks_examples`）：
   这句一直在 SYSTEM_PROMPT 里，TOOLS_DOC 里本来就没有。
5. 顺延/核对规则断言（`test_system_prompt_has_verify_rule` /
   `test_system_prompt_has_deferral_rule`）→ 断言对象改成
   skills/reminder/SKILL.md（`test_reminder_skill_has_verify_rule` /
   `test_reminder_skill_has_deferral_rule`）：规则已搬进技能文件，
   SYSTEM_PROMPT 里不再有。
6. 其余旧工具名断言（`add_reminder` / `update_reminder` /
   `list_reminders` / `add_todo` / `remember_fact` 等工具调用）→
   全部改走 ReminderService / TodoService / file_state，返回字符串
   与原来工具的一字不差，断言本身保留；`test_permissions.py` 另加
   `test_old_tool_names_are_unknown_now`，锁死旧工具名一律 deny。
