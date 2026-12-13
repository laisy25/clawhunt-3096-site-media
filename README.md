# S4-SITE-036 · 官网媒体上传：类型校验、多尺寸派生图与引用计数

商务会员空间平台官网后台的图片媒体服务。一个上传入口（`POST /api/site-admin/media`）、一个筛选列表
（`GET /api/site-admin/media`）、一个带引用保护的删除（`DELETE /api/site-admin/media/{id}`）。

- 上传只认 JPG / PNG / WebP，**按文件头魔数判定真实类型**，扩展名与声明的 Content-Type 只做交叉核对；
- 单文件上限 5MB；`alt_text` 必填且不超过 60 字；可选裁剪 `x/y/width/height`（四个参数必须同时给）；
- 处理一律「解码像素 → 重新编码」，**EXIF（含 GPS）/XMP/ICC 不会进入任何输出**；
- 按 480 / 960 / 1440 / 1920 生成 WebP 派生图，**永不放大**，原宽不是命名档位时补一档原宽；
- 二进制写客户自有 S3 兼容存储（endpoint、桶名、AK/SK 全部来自环境变量），库里只存 key 与元数据；
- 对外 URL 一律是官网域名下的 `/media/...`，响应体里不出现桶名和存储 endpoint；
- 删除前检查引用：仍有页面引用 → `409` 并返回引用页面清单；无引用 → 软删除 + 清理对象。

## 快速开始

```bash
python -m pip install -r requirements.txt
cp .env.example .env              # 按实际环境填写，不要提交 .env

export $(grep -v '^#' .env | xargs)   # Windows PowerShell 用 $env:NAME="..."
alembic upgrade head                   # 建表（生产唯一入口）
uvicorn app.main:build_app --factory --host 127.0.0.1 --port 8080
```

健康检查：`curl http://127.0.0.1:8080/healthz` → `{"status":"ok",...}`

## 接口

### 1. 上传

```bash
curl -X POST http://127.0.0.1:8080/api/site-admin/media \
  -H "X-Org-Id: 11111111-1111-4111-8111-111111111111" \
  -H "X-Site-Id: 22222222-2222-4222-8222-222222222222" \
  -H "X-Roles: site_admin" \
  -F "file=@samples/gps_1600x1200.jpg;type=image/jpeg" \
  -F "alt_text=园区大堂实景" \
  -F "x=100" -F "y=80" -F "width=1200" -F "height=800"
```

201 响应（节选）：

```json
{
  "id": "…",
  "file_name": "gps_1600x1200.jpg",
  "mime_type": "image/jpeg",
  "size_bytes": 51234,
  "width": 1200,
  "height": 800,
  "alt_text": "园区大堂实景",
  "checksum_sha256": "…",
  "usage_count": 0,
  "url": "https://www.member-space.test/media/<org>/<site>/<id>/original.jpg",
  "variants": [
    {"width": 480, "height": 320, "format": "webp", "bytes": 9123,
     "url": "https://www.member-space.test/media/<org>/<site>/<id>/480w.webp"},
    {"width": 1200, "height": 800, "format": "webp", "bytes": 30456,
     "url": "https://www.member-space.test/media/<org>/<site>/<id>/1200w.webp"}
  ],
  "deduplicated": false
}
```

同一个站点重复上传内容相同的图（按清洗后内容的 SHA-256）会直接返回已有记录，`deduplicated=true`。
去重命中时**保留首次入库的 `alt_text` 与 `file_name`**，不会用后一次的值覆盖；要改文案请走页面侧的更新流程。

### 2. 列表

```bash
curl "http://127.0.0.1:8080/api/site-admin/media?file_name=spring&mime=image/png&page=1&page_size=20" \
  -H "X-Org-Id: …" -H "X-Site-Id: …" -H "X-Roles: site_admin"
```

返回 `{items, total, page, page_size, pages}`；`file_name` 是大小写不敏感的模糊匹配（`%`、`_` 已转义），
`mime` 只接受三种受支持的类型，其他值返回 `422 mime_filter_unsupported`；软删除的记录不出现。

### 3. 删除

```bash
curl -X DELETE http://127.0.0.1:8080/api/site-admin/media/<media_id> \
  -H "X-Org-Id: …" -H "X-Site-Id: …" -H "X-Roles: site_admin"
```

- 无引用：`200`，返回 `{id, deleted_at, storage_cleanup, removed_variants}`，记录软删除、对象异步清理
  （清理失败时 `storage_cleanup=pending` 并置 `cleanup_pending=true` 交给补偿任务，接口不因此失败）；
- 有引用：`409`，body 形如

```json
{
  "code": "media_in_use",
  "message": "该图片仍被 2 处页面引用，请先在页面里替换后再删除",
  "media_id": "…",
  "usage_count": 2,
  "references": [
    {"page_id": "…", "page_title": "关于我们", "page_slug": "about-us", "block_key": "hero",
     "url": "https://www.member-space.test/about-us"}
  ]
}
```

## 校验与处理规则

| 规则 | 行为 | 错误码 |
| --- | --- | --- |
| 文件头魔数 | 只放行 `FF D8 FF`(JPEG)、`89 50 4E 47 0D 0A 1A 0A`(PNG)、`RIFF….WEBP`，其他一律拒绝 | `415 image_magic_not_allowed` |
| 扩展名 | 只接受 `.jpg/.jpeg/.png/.webp`，且必须与魔数一致 | `415 image_extension_not_allowed` / `image_extension_magic_mismatch` |
| 声明类型 | multipart 的 Content-Type 与魔数不一致即拒绝（`application/octet-stream` 视作未声明） | `415 image_content_type_mismatch` |
| 可解码性 | 魔数对但 Pillow 解不开（截断、损坏）也拒绝 | `415 image_decode_failed` |
| 大小 | 读取上限 = 5MB + 1 字节，超出立即拒绝，不先落盘 | `413 file_too_large` |
| alt_text | 去首尾空白后必填，字符数 ≤ 60 | `422 alt_text_required` / `alt_text_too_long` |
| 裁剪 | `x/y/width/height` 必须同时提供、非负、宽高 > 0、不得越界；按 EXIF 方向摆正后的像素坐标裁剪 | `422 crop_incomplete` / `crop_invalid` / `crop_out_of_bounds` |

两个边界口径：

- **60 字怎么数**：`len(str)`，即 Unicode 码点计数。全角汉字、全角标点各计 1，emoji 计 1（组合
  emoji 的多个码点按码点数），不做字节数换算。前端按同一口径校验即可。
- **裁剪坐标在哪个坐标系**：先 `exif_transpose` 摆正，再按摆正后的像素坐标裁剪。例：手机竖拍照片
  像素 1600×800、Orientation=6，摆正后是 800×1600，此时 `width=800,height=600` 取的是竖向图的
  上部 800×600 区域；原图若带 Orientation 而未摆正，前端预览与后端裁剪会对不上。


派生档位规则（`app/imaging.py: plan_widths`）：

1. 480/960/1440/1920 中所有小于原宽的档位都生成；
2. 原宽本身不大于 1920 时补一档「原宽」——所以 **800px 原图得到 480 与 800 两档，不出现 960 及以上**；
3. 原宽大于 1920（例如 2400）时只出四个命名档位；
4. 原宽小于 480（例如 300）时命名档位为空，只出原宽一档，**任何情况下都不放大**。

清洗：`ImageOps.exif_transpose` 先按拍摄方向摆正，再裁剪、缩放；所有输出都用 Pillow 从像素重新编码，
不传 `exif` / `icc_profile` / `xmp` 参数，因此原图与每个派生图都带不出 GPS、相机型号、拍摄时间。

## 配置

全部来自环境变量，缺必填项时进程拒绝启动（`ConfigError`）。

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | 是 | PostgreSQL 16 连接串，例 `postgresql+psycopg://user:pass@127.0.0.1:5432/site` |
| `S3_ENDPOINT` | 是 | S3 兼容网关地址，例 `https://s3.internal.example`，支持带路径前缀 |
| `S3_BUCKET` | 是 | 媒体桶名 |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | 是 | 网关凭证，只从环境变量读 |
| `S3_REGION` | 否 | SigV4 区域，默认 `cn-north-1` |
| `S3_SESSION_TOKEN` | 否 | 临时凭证时的会话 token |
| `MEDIA_PUBLIC_BASE_URL` | 否 | 官网域名，例 `https://www.member-space.test`；留空则响应只给相对路径 |
| `MEDIA_PUBLIC_PREFIX` | 否 | 对外路径前缀，默认 `/media`；桶内 key 始终是 `media/…`，换前缀只改这里 |
| `MEDIA_MAX_UPLOAD_BYTES` | 否 | 默认 `5242880`（5MB）。**默认值就是验收值**，覆盖只用于非验收环境 |
| `MEDIA_DERIVATIVE_WIDTHS` | 否 | 默认 `480,960,1440,1920` |
| `MEDIA_ALT_TEXT_MAX_CHARS` | 否 | 默认 `60` |
| `S3_TIMEOUT_SECONDS` | 否 | 默认 `10` |
| `IAM_DEFAULT_ORG_ID` / `IAM_DEFAULT_SITE_ID` / `IAM_DEFAULT_ACTOR` | 否 | 只给本地联调用；真实部署由 S2-IAM 注入请求头 |

## 与外部系统的对接点

- **S2-IAM（身份与数据范围）**：`app/api.py: actor_from_headers` 是接口桩。它从 `X-Org-Id`、`X-Site-Id`、
  `X-Actor-Id`、`X-Roles` 取身份；**缺少 `X-Roles` 或其中没有 `site_admin` 一律 `403 forbidden`**，
  不会因为漏带请求头而放行。三个接口（含 `GET` 与 `DELETE`）都要带该头。
  角色按精确值匹配、**区分大小写**：`X-Roles: SITE_ADMIN` 同样 403，网关需注入小写 `site_admin`；
  逗号分隔的多角色（如 `crm_sales,site_admin`）命中一个即可。接真 S2-IAM 时只替换这一个依赖，路由与业务代码不动。
  缺省租户值 **只用于本地联调**，生产必须由网关注入，不允许客户端自报。
- **反向代理（`/media/` → 桶内 `media/`）**：桶里的 key 是 `media/<org>/<site>/<media_id>/<档位>.webp`，
  对外路径默认就是 `/media/...`（前缀可用 `MEDIA_PUBLIC_PREFIX` 改，例如 `/static`，桶内 key 不动）。
  `deploy/nginx-media.conf` 是等价配置示例（只读、长缓存、按后缀给 Content-Type，
  不暴露桶地址）；若改了公开前缀，代理的 `location` 要同步改成同一前缀。
- **S3 兼容网关**：`app/storage.py` 是自带的 SigV4 客户端，只依赖 httpx；路径式寻址，
  对 MinIO / 云厂商 S3 网关/ AWS S3 通用。生产建议再加一层网关侧的生命周期与防篡改策略。
- **官网页面保存流程**：页面保存时调用 `MediaService.attach_usage(...)`（同一事务内）登记引用，
  删除时才能给出准确的引用页面清单；历史数据可用 `recompute_usage_counts` 对账。

## 数据模型

| 表 | 用途 | 关键约束 |
| --- | --- | --- |
| `site_media` | 媒体主记录（元数据、原图 key、引用计数、软删除） | 部分唯一索引 `(org_id, site_id, checksum_sha256) WHERE deleted_at IS NULL` 做去重 |
| `site_media_variant` | 每个派生档位一行（宽、高、格式、字节数、key） | 唯一 `(media_id, width)` |
| `site_media_usage` | 页面引用（page_id、slug、title、block_key） | 部分唯一 `(media_id, page_id, block_key) WHERE deleted_at IS NULL`，登记幂等 |

业务表统一带 `id(UUID)`、`org_id`、`site_id`、`created_at`、`created_by`、`updated_at`、`deleted_at`；
图片字节不进库。

## 运行与测试

```bash
python -m pip install -r requirements.txt
python -m pytest                     # 全量用例，见 evidence/tests.txt
```

本机实跑结果（Windows 11 / Python 3.14 / PostgreSQL 16 / S3 替身验签）：

```
=============================== 53 passed, 1 warning in 49.55s ===============================
```

四条验收标准与用例的对应关系（逐条 -v 输出见 `evidence/ac-assertions.txt`）：

| 验收 | 用例 |
| --- | --- |
| GPS 字段读不到 | `tests/test_exif_and_derivatives.py::test_gps_and_all_exif_removed_from_every_output` |
| 800px 只出 480 与 800 | `tests/test_exif_and_derivatives.py::test_width_800_generates_480_and_800_only` |
| 被引用删除 409 + 页面清单 | `tests/test_list_delete.py::test_delete_referenced_media_returns_409_with_pages` |
| .png 文本被拒 | `tests/test_upload_validation.py::test_png_extension_with_text_content_is_rejected` |

测试需要 **真 PostgreSQL 16**：设置 `PG_BIN` 指向 `initdb/pg_ctl/postgres` 所在目录（或 `PG_TEST_DSN`
直接用外部库）。没有外部库时，`tests/conftest.py` 会自己 `initdb` 一个临时实例、跑完 `pg_ctl stop` 并删除数据目录；
Windows 上若存在 `PG_HIDDEN_START`（**可选，脚本不在本仓库内**，默认找 `../clawhunt-mcp/pg-hidden-start.vbs`）
就用 `wscript` 隐藏启动；找不到时自动退回 `pg_ctl start -w`（本轮在 Windows 上就是走这条回退路径实跑的）。
对象存储用 `tests/fake_s3.py`：**起真实 HTTP 服务并逐字节复核 SigV4 签名与
`x-amz-content-sha256`**，签名不对直接 403，所以客户端签名与请求体完整性是被真实验证过的。

```bash
python -m pytest tests/test_upload_validation.py -v      # 验收 4：.png 文本被拒
python -m pytest tests/test_exif_and_derivatives.py -v   # 验收 1、2：GPS 清洗 + 800→480/800
python -m pytest tests/test_list_delete.py -v            # 验收 3：409 + 引用页面清单
python -m pytest tests/test_migrations.py -v             # Alembic 升/降级
python tools/make_evidence.py                            # 重跑并刷新 evidence/tests.txt
python tools/smoke_http.py                               # 起真 uvicorn，四条验收在真 HTTP 上逐条打一遍
python tools/run_oracle.py                               # 临时 PG + 迁移 + 三个 oracle + 1 条负例，一键复跑
```

`tools/smoke_http.py` 与 `tools/run_oracle.py` 都会自己 `initdb` 临时 PostgreSQL 16、跑完
`pg_ctl stop -m immediate` 并删数据目录，不依赖任何外部服务；两者的实跑记录分别是
`evidence/http-smoke.txt` 与 `evidence/oracle-run.txt`。

53 个用例覆盖：魔数/扩展名/声明类型/损坏文件/超过 5MB/空文件/alt 边界/角色（含漏带角色头必须 403）、
GPS 与 EXIF 全清、档位（800、400、2400、1600、1920、480）、EXIF 方向、裁剪（成功/越界/缺参/负值）、去重、
列表筛选分页、软删除、409 引用清单、计数对账、站点隔离、SigV4 验签与读写删、Alembic 升降级、
对外路径前缀可配置、对象存储写失败补偿、删对象失败补偿标记、接口契约与 LIKE 通配符转义。

## 独立对照（不 import 被测代码）

pytest 与被测代码共用同一份实现，规则抄错时用例会跟着错。下面三个脚本走另一条路径算标准答案，
任一不一致即非零退出（都不 `import app/`，只依赖 Pillow / psycopg）：

| 脚本 | 核对什么 | 命令 |
| --- | --- | --- |
| `tools/oracle_widths.py` | 按验收规则独立重算档位，遍历标准答案表与随机/邻界宽度；`--db` 再与 `site_media_variant` 的实存宽度、对象 key 逐档比对 | `python tools/oracle_widths.py --self-test`／`python tools/oracle_widths.py --db` |
| `tools/oracle_usage.py` | 直接数 `site_media_usage` 的有效行，与接口返回的 `site_media.usage_count` 对账（验收 3 的引用计数） | `python tools/oracle_usage.py --media <uuid>` |
| `tools/seed_usage.py` | 页面保存流程（本单外）未上线时的过渡灌注：幂等写引用行，让验收方不必等它上线就能复现 409 | `python tools/seed_usage.py --media <uuid> --pages pages.json` |

`samples/pages.json` 就是上面命令用的页面清单样例（`page_title` / `page_slug` / `block_key`，`page_id` 缺省时按 slug 用 uuid5 稳定生成），
两条记录对应验收 3 的「关于我们 / about-us / hero」与「联系我们 / contact / banner」。

实跑记录见 `evidence/oracle-run.txt`，其中包含一条负例：把 `usage_count` 改成 7 后 `oracle_usage` 返回 rc=1，
说明"对账一致"不是脚本恒绿。`--db` 与 `oracle_usage.py` 需要 `DATABASE_URL`（`postgresql://` 与
`postgresql+psycopg://` 两种写法都接受）。`seed_usage.py --clear-only` 只清除引用、不重新灌注，
用来演示「解除引用后即可删除」；`tools/run_oracle.py` 会把上面这串步骤（含负例）一键跑完。

## 目录

```
app/            config 错误码 模型 会话 影像处理 存储客户端 服务 接口 入口
alembic/        迁移（0001_site_media）
tests/          53 个用例 + 真 HTTP 的 S3 替身
tools/          pg_local（临时 PG 实例）、make_samples、make_evidence、oracle_widths、oracle_usage、seed_usage、
                run_oracle（一键复跑对照）、smoke_http（真 uvicorn 的 HTTP 冒烟）
deploy/         nginx 反向代理示例
samples/        样例图片（含带 GPS 的 JPG 与伪装成 .png 的文本）、pages.json 引用页面样例
evidence/       tests.txt、ac-assertions.txt、http-smoke.txt 实跑输出；oracle-run.txt 独立对照记录
```

## 范围与边界

本单只做官网媒体接口。不包含：图片审核与敏感内容识别、CDN 刷新与预热、前端上传组件、
视频/PDF 等其他媒体类型、桶内历史对象迁移、多语言 alt_text 版本管理。这些都在其他工单，
接口层已经留好 `attach_usage` 与 `cleanup_pending` 两个扩展点。

样例数据全部为程序生成的虚构图片，不含任何真实个人信息或企业信息；交付物中不出现客户名称。
