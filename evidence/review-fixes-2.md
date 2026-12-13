# 第二轮独立复核记录（S4-SITE-036）

本文件记录第二轮的复核方式、发现的问题与修正。第二轮**不复用第一轮的结论**：仓库重新匿名 clone，
所有结论都以本轮自己跑出来的输出为准；第一轮的 `evidence/review-fixes.md` 只当线索。

## 一、复核方式

```bash
# 1. 匿名 clone（不带任何凭证）
git clone https://github.com/laisy25/clawhunt-3096-site-media.git repo
cd repo && git rev-parse HEAD          # 889d4f1a5bc7e73fafc0b72f8c2ee812033529c0

# 2. 真 PostgreSQL 16（外部 bin，非仓库内）+ 交付说明里的原样命令
python -m pip install -r requirements.txt
python -m pytest                       # 53 passed, 1 warning in 48.04s（复核当时）
```

- `git ls-remote` 的 `HEAD` 与 `refs/heads/main` 同为 `889d4f1…`；raw 文件匿名可取（HTTP 200）。
- 集群版本 `PostgreSQL 16.9`；本轮在 **Windows + 外部 PG16** 上实跑，Linux/CI 未跑（仓库无 CI）。
- 本轮额外用一份**不依赖仓库断言**的独立脚本（复跑后已删除，不属于交付物）过了 100 项检查：
  鉴权矩阵 36 项、公开前缀 18 项、四条验收与边界 46 项。除 1 项脚本自身写错的期望值外全部通过。

## 二、本轮发现并修正的问题

### 问题 1（文档回归，第一轮修鉴权带出来的）：列表 / 删除的 curl 示例漏了 `X-Roles`

- **证据**：第一轮把 `actor_from_headers` 改成「缺 `X-Roles` 一律 403」之后，README 第 2、3 节的两条
  curl 示例仍只带 `X-Org-Id`/`X-Site-Id`。照抄这两条命令会**直接 403**，与「三个接口都要带角色头」矛盾。
  本轮实测：带 `X-Org-Id`/`X-Site-Id` 但不带 `X-Roles` → `403 {"code":"forbidden"}`。
- **修正**：两条示例补 `-H "X-Roles: site_admin"`；IAM 对接点那段补写「三个接口（含 GET 与 DELETE）都要带该头」。
- **验证**：`python -m pytest` 仍 53 passed；按修正后的示例带齐三个头 → 列表 200、删除 200。

### 问题 2（文档口径）：角色匹配的大小写与多角色规则没写明

- **证据**：实现是精确比较 `site_admin in roles`，因此 `SITE_ADMIN` / `Site_Admin` 一律 403；
  逗号分隔的多角色（`crm_sales,site_admin`、带空格的 ` crm_sales , site_admin `）可以通过。
  这些行为此前只在代码里，文档只写了「没有 site_admin 就 403」。
- **修正**：README 写明「精确值匹配、区分大小写；多角色命中一个即可」。
- **验证**：本轮实测 POST/GET/DELETE 三个接口 × 9 种非法头（漏带、空值、`[]`、纯空白、纯逗号、
  `crm_sales`、`SITE_ADMIN`、`Site_Admin`、`site_admin_fake`）全部 403；`site_admin` 与多角色组合全部放行，
  正常路径没有被误伤；非法角色的 DELETE 之后记录仍在列表里。

### 问题 3（测试缺口）：`DELETE` 没有覆盖「漏带角色」

- **证据**：第一轮新增的 `test_missing_role_header_is_rejected` 只断言了 POST 与 GET。
  DELETE 是三个接口里最有破坏性的一个，缺这条覆盖等于把风险最高的路径留在回归网外。
- **修正**：在该用例里补 DELETE 断言——不带角色头 `403 forbidden`，且该记录之后仍在列表里（没被删）。
- **验证**：用例仍计入原有用例（总数仍 53），全量 `53 passed`。

### 问题 4（文档准确性）：交付说明里的行号已随第一轮改动漂移

- **证据**：说明里 `app/api.py:84/122/144`、`app/storage.py:78/126` 是**首交 `c3d60e2`** 的行号；
  第一轮加了注释行、给 `public_path` 加了 prefix 参数后，`889d4f1` 的实际行号是
  `app/api.py:85/123/145`、`app/storage.py:85/133`（`app/imaging.py:62/73/164`、
  `app/service.py:67/191/269/339` 未变）。照着旧行号去 `889d4f1` 里找会指到空行/函数体中间。
- **修正**：交付说明改成最终 commit 的行号，并注明第一轮记录的 `156/211 行`、旧行号属于 `c3d60e2`。
  仓库内 `evidence/review-fixes.md` 是「第一轮针对 `c3d60e2` 的记录」，保留原文不动。

## 三、本轮逐条复核结论（全部本轮实跑）

| 项 | 结论 | 本轮证据 |
| --- | --- | --- |
| 验收 1 · GPS/EXIF 读不到 | 通过 | 样例本身带 GPS+EXIF；上传后从 S3 替身取回原图 + 4 个派生图，逐个 `getexif()=={}`、GPS IFD 空、`info` 无 `exif`、字节里无相机串 |
| 验收 2 · 800px 只出 480/800 | 通过 | 档位 `[480, 800]`、高度 `[360, 600]`，960/1440/1920 均不出现；桶内 key 与派生图实际像素宽都是 480/800 |
| 验收 3 · 被引用删除 409 + 引用页面 | 通过 | `409 media_in_use`、`usage_count=2`、引用页「关于我们/联系我们」含 page_id/slug/block_key；409 后记录与对象都未删；解除一条仍 409（count=1）；全部解除后 200 且对象清空 |
| 验收 4 · .png 文本被拒 | 通过 | `415 image_magic_not_allowed`，S3 替身零写入；把扩展名换成 `.jpg` 同样 415 |
| 第一轮修的鉴权洞 | 通过 | 见问题 2 的 36 项矩阵 |
| `MEDIA_PUBLIC_PREFIX` | 通过 | 默认 `/media` 行为不变；改 `/static` 后原图与全部派生图 URL 变、**桶内 key 仍 `media/…` 且逐字节一致**；`from_env` 默认 `/media`、`/static/` 归一化、不带 `/` 报 `ConfigError` |
| 边界与错误码 | 通过 | 真 GIF→415、魔数对但内容坏→415 `image_decode_failed`、5MB+1→413（`max_bytes=5242880`）、越界裁剪→422 `crop_out_of_bounds`、300px→`[300]` 不放大、裁剪 500x400→`[480, 500]` |
| 三条复跑驱动 | 通过 | `python tools/smoke_http.py` 四条验收在真 uvicorn+真 PG+真 HTTP S3 上全过；`python tools/run_oracle.py` 三个不 import `app/` 的 oracle 全过并含 1 条预期失败负例（rc=1）；跑完 `var/` 为空、无残留实例 |
| 匿名可复跑 | 通过 | 空目录匿名 clone + `pip install -r requirements.txt` + `python -m pytest` → `53 passed` |

## 四、仍然无法验证的部分（如实保留，与第一轮一致）

1. **客户真实 S3 兼容网关未联调**：只对自建真 HTTP 替身（真实复核 SigV4 与 `x-amz-content-sha256`）验过，
   endpoint / region / 路径式寻址 / 桶策略需在客户环境跑一次 PUT/GET/HEAD/DELETE 冒烟。
2. **无 CI、无 Linux 实跑**：仓库没有 CI 配置；两轮都只在 Windows + 外部 PG16 上实跑。
   `tools/pg_local.py` 的 `pg_ctl start -w` 回退分支已在 Windows 上实跑（本轮通过 `PG_HIDDEN_START`
   指向不存在的路径强制走该分支）；Linux 下同一分支未实跑。
3. **补偿 worker 不在本单**：删除时对象清理失败只落 `storage_cleanup=pending` + `cleanup_pending=true`，
   `200` 不因此失败；定时补偿任务需平台侧实现，本仓库**没有**该 worker。
4. **无并发压测**：去重依赖部分唯一索引，代码有撞索引回收逻辑，但没有真实并发数据。
5. **S2-IAM 仍是请求头桩**：本单不含 IAM 本体，生产必须由网关注入请求头，不能由客户端自报。
