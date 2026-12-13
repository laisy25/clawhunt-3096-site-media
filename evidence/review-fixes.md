# 第一轮独立复核与修正记录（S4-SITE-036）

本文件记录「交付方交完 → 验收方独立复核」这一轮的核对方式、发现的问题、修正内容与复跑证据。
复核在**匿名 clone 的公开仓库**、**全新临时 PostgreSQL 16** 上完成，不依赖交付方当时的机器状态。

## 一、复核方式

```bash
# 1. 匿名拉取（不带任何凭证），并检出交付说明里的 commit
git -c credential.helper= clone --no-checkout https://github.com/laisy25/clawhunt-3096-site-media.git repo
cd repo
git checkout --detach c3d60e21bbf305025ab323087c4d8b72166dbe90
git rev-parse HEAD        # c3d60e21bbf305025ab323087c4d8b72166dbe90

# 2. 临时 PostgreSQL 16（本机 bin 目录，非仓库内）
export PG_BIN=/path/to/postgresql16/bin
python -m pip install -r requirements.txt
python -m pytest          # 51 passed, 1 warning in 67.88s（复核基线）
```

拉取与复跑都通过：`git ls-remote` 的 `HEAD` 与 `refs/heads/main` 都指向 `c3d60e2…`，
仓库页与 raw 文件匿名可读，`git ls-files` 可读；测试会话自行 `initdb`/`pg_ctl stop` 并删除数据目录，
跑完 `var/` 为空、没有残留 `postgres.exe`（本次复核全程使用 `PG_BIN` 指向的外部 PG16）。

## 二、交付说明点名的文件与行号核对（全部命中）

| 说明里的位置 | 实际内容 | 结论 |
| --- | --- | --- |
| `app/api.py:84/122/144` | POST / GET / DELETE 三个路由装饰器 | 一致（文件 156 行） |
| `app/imaging.py:62/73/164` | `sniff_mime` / `plan_widths` / `process` | 一致（文件 236 行） |
| `app/storage.py:78/126` | `signed_headers` / `put_object` | 一致（文件 211 行） |
| `app/service.py:67/191/269/339` | `upload` / `list_media` / `delete_media` / `attach_usage` | 一致（文件 488 行） |
| `tests/...::test_gps_and_all_exif_removed_from_every_output` 等 4 条 | 均存在且是四条验收的用例 | 一致 |
| `alembic/versions/0001_site_media.py`、`deploy/nginx-media.conf`、`tools/*`、`samples/*` | 均存在 | 一致 |

## 三、复核中发现并已修正的问题

### 问题 1（代码 + 文档不符）：漏带 `X-Roles` 等于放行，与「要求 site_admin 角色」矛盾

- **证据**：`actor_from_headers(settings, {})` 返回默认租户的 `Actor`；POST 不带任何身份头也能 201。
  原判断是 `if roles and ROLE_SITE_ADMIN not in roles`，`roles` 为空时整段校验被跳过；
  而 README 与交付说明都写「要求 `site_admin` 角色」。原用例只覆盖「角色不符」，没覆盖「没带角色头」。
- **修正**：`app/api.py` 改为 `if ROLE_SITE_ADMIN not in roles` —— 角色缺失与角色不符同样 `403 forbidden`，
  并在 `detail` 里回 `required_role`；新增用例 `tests/test_upload_validation.py::test_missing_role_header_is_rejected`
  （POST 与 GET 都断言 403）；README 同步写明。
- **验证**：`python -m pytest tests/test_upload_validation.py -v` → 新增用例 PASSED；
  全量由 51 → 53 个用例，仍全绿。

### 问题 2（死配置 + 文档不符）：`MEDIA_PUBLIC_PREFIX` 被解析但从未生效

- **证据**：`grep -n media_public_prefix` 只有 `app/config.py` 的解析/校验，业务侧拼 URL 走
  `storage.public_path(key)`，把 `/media` 写死；README 却把该变量列为可配置项。
  客户若把反代前缀改成别的值，接口返回的 URL 仍是 `/media/...`。
- **修正**：`app/storage.py: public_path(key, prefix="/media")` 接收前缀（桶内 key 仍固定 `media/` 打头）；
  `app/service.py` 新增 `_public_url()` 统一用 `settings.media_public_prefix` 拼对外 URL；
  新增用例 `tests/test_api_contract.py::test_public_media_prefix_from_settings_is_used`
  （`prefix=/static` 时原图与全部派生图 URL 都以 `/static/` 开头，桶内 key 仍是 `media/…`）。
- **验证**：新用例 PASSED；默认前缀用例（`/media/...`）全部保持通过，默认行为不变。

### 问题 3（文档可复现性）：`PG_HIDDEN_START` 指向仓库外脚本，第三方会误以为仓库自带

- **证据**：默认值 `../clawhunt-mcp/pg-hidden-start.vbs` 是交付方工作区里的文件，**不在仓库内**
  （`git ls-files` 无此文件）；README 原文读起来像仓库自带。
- **修正**：README 写明该脚本「可选、不在本仓库内」，缺失时自动退回 `pg_ctl start -w`；
  本轮复核正是走这条回退路径在 Windows 上实跑通过的（说明回退分支可用，不再是"未实跑"的盲区）。
- **验证**：全新 clone + `PG_BIN` 外部 PG16 → `53 passed, 1 warning in 48.81s`。

### 问题 4（口径含糊）：去重命中会静默保留首次的 `alt_text` / `file_name`

- **证据**：`upload()` 命中 `_find_active_by_checksum` 直接 `return existing, True`，不更新文案字段。
  行为本身合理（幂等去重），但 README 只说了「直接返回已有记录」，没说文案不会被覆盖。
- **修正**：README 补一句「去重命中时保留首次入库的 alt_text 与 file_name，不会用后一次的值覆盖」。

### 问题 5（证据口径）：HTTP 冒烟里的 409 用 `seed_usage.py` 直接写库，不是页面保存入口

- **说明**：pytest 的验收 3 用例走的是真实服务入口 `MediaService.attach_usage`（同一事务、幂等）；
  而 `evidence/http-smoke.txt` 里造引用用的是过渡工具 `tools/seed_usage.py`（直接 SQL 写引用行）。
  两者都在 README 里写了，但交付说明原文「验收 3 的用例走真实服务入口，不是往库里塞假数据」
  容易被读成冒烟也走服务入口。交付说明已改为分别描述。
- **未改代码**：这是证据描述问题，不改实现。

## 四、验收逐条的独立复跑结论

| 验收 | 复核结果 | 证据 |
| --- | --- | --- |
| 1 · 带 GPS 的 JPG 派生图读不到 GPS | 通过：原图 + 全部派生图 `getexif()=={}`、GPS IFD 为空、无相机字符串 | `evidence/ac-assertions.txt`、`evidence/http-smoke.txt`（`exif_tags=0 gps={}` ×5） |
| 2 · 800px 只出 480 与 800 | 通过：档位 `[480, 800]`，高度 `[360, 600]`，960/1440/1920 均不出现 | 同上；oracle 独立重算 208 个随机/邻界宽度失败 0 |
| 3 · 被引用删除 409 + 页面清单 | 通过：`409 media_in_use`，`usage_count=2`，`references` 含「关于我们/about-us/hero」「联系我们/contact/banner」；409 后对象与记录都未被删 | `evidence/ac-assertions.txt`、`evidence/http-smoke.txt` |
| 4 · `.png` 扩展名 + 文本内容被拒 | 通过：`415 image_magic_not_allowed`，且拒绝时 S3 替身零写入 | 同上 |

复核基线（修正前）`51 passed`；修正后全量与证据：

```
$ python tools/make_evidence.py
======================= 53 passed, 1 warning in 48.81s ========================

$ python -m pytest -v --no-header <四条验收用例>
======================== 4 passed, 1 warning in 12.57s ========================

$ python tools/smoke_http.py
四条验收在真 HTTP 上全部通过（1 → 2 → 4 → 3 顺序执行）

$ python tools/run_oracle.py
全部对照通过（含 1 条预期失败的负例）
```

## 五、仍然无法验证的部分（如实保留）

1. **客户真实 S3 兼容网关**：本单与复核都只对自建真 HTTP 替身验签联调，未连客户网关
   （endpoint/区域/桶策略/路径式寻址需在客户环境跑一次 PUT/GET/HEAD/DELETE 冒烟）。
2. **Linux / CI**：仓库无 CI 配置；本轮先在 Windows + 外部 PG16 复跑，Linux 下的
   `pg_ctl` 分支未被真实执行（Windows 的回退分支已实跑）。
3. **补偿 worker**：清理失败只落 `cleanup_pending=true` + `storage_cleanup=pending`，
   定时补偿任务不在本单范围。
4. **并发压测**：去重靠部分唯一索引兜底并有撞索引回收逻辑，但没有真实并发压测数据。
5. **S2-IAM 真实接入**：仍是请求头接口桩（本轮已把「漏带角色」的放行洞堵上），
   真实网关的签名/会话校验需在集成时替换该依赖。
