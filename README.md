# 展会行业情报

[该MCP服务提供企业关键词模糊搜索、企业参展记录、展会场馆、展会搜索、参展商筛选及展会参展企业等展会大数据查询功能。](https://www.handaas.com/)


## 主要功能

- 🔍 企业关键词模糊搜索
- 📋 企业参展记录查询
- 🏟️ 展会场馆搜索
- 🎪 展会搜索（支持按城市/时间本地筛选）
- 🏢 参展商筛选
- 📊 展会参展企业查询
- 🔎 相似展会查询
- 📑 企业招投标参与记录查询

## 环境要求

- Python 3.10+
- 依赖包：python-dotenv, requests, mcp, pydantic

## 本地快速启动

### 1. 克隆项目
```bash
git clone https://github.com/handaas/exhibition-mcp-server
cd exhibition-mcp-server
```

### 2. 创建虚拟环境&安装依赖

```bash
python -m venv mcp_env && source mcp_env/bin/activate
pip install -r requirements.txt -c constraints.txt
```

### 3. 环境配置

复制环境变量模板并配置：

```bash
cp .env.example .env
```

编辑 `.env` 文件，配置以下环境变量：

```env
INTEGRATOR_ID=your_integrator_id
SECRET_ID=your_secret_id
SECRET_KEY=your_secret_key
```

### 4. streamable-http启动服务

```bash
python server/mcp_server.py streamable-http
```

服务将在 `http://localhost:8000` 启动。

#### 支持启动方式 stdio 或 sse 或 streamable-http

### 5. Cursor / Cherry Studio MCP配置

```json
{
  "mcpServers": {
    "handaas-exhibition-mcp-server": {
      "type": "streamableHttp",
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

## STDIO版安装部署

### 设置Cursor / Cherry Studio MCP配置

```json
{
  "mcpServers": {
    "exhibition-mcp-server": {
      "command": "uv",
      "args": ["run", "mcp", "run", "{workdir}/server/mcp_server.py"],
      "env": {
        "PATH": "{workdir}/mcp_env/bin:$PATH",
        "PYTHONPATH": "{workdir}/mcp_env",
        "INTEGRATOR_ID": "your_integrator_id",
        "SECRET_ID": "your_secret_id",
        "SECRET_KEY": "your_secret_key"
      }
    }
  }
}
```

## 使用官方Remote服务

### 1. 直接设置Cursor / Cherry Studio MCP配置

```json
{
  "mcpServers": {
    "exhibition-mcp-server":{
      "type": "streamableHttp",
      "url": "https://mcp.handaas.com/exhibition/exhibition_bigdata?token={token}"
      }
  }
}
```

### 注意：integrator_id、secret_id、secret_key及token需要登录 https://www.handaas.com/ 进行注册开通平台获取


## 可用工具

本服务共提供 **8 个工具**：

| 序号 | 工具英文名 | 工具中文名 | 核心说明 |
| ---: | --- | --- | --- |
| 1 | `exhibition_bigdata_fuzzy_search` | 关键词查询企业 | 企业关键词模糊查询 |
| 2 | `exhibition_bigdata_exhibition_participation` | 企业参展信息 | 查询企业参展记录 |
| 3 | `exhibition_bigdata_exhibition_venue_search` | 展馆查询 | 搜索展会场馆 |
| 4 | `exhibition_bigdata_exhibition_search` | 展会搜索 | 搜索展会 |
| 5 | `exhibition_bigdata_exhibitor_search` | 展商查询 | 筛选参展商 |
| 6 | `exhibition_bigdata_exhibition_exhibitors` | 参展企业 | 查询展会参展企业 |
| 7 | `exhibition_bigdata_similar_exhibitions` | 相似展会 | 查询与指定展会同行业或主题相近的相似展会列表 |
| 8 | `exhibition_bigdata_bidding_info` | 企业招投标信息 | 查询企业参与的招标与中标公告明细、标的物、项目地区与金额 |

> **通用约定**
> - `pageIndex`、`pageSize` 都是整数；`pageIndex` 从1开始，`pageSize` 是**每页返回条数**（1-50），不是分页结束位置或偏移量。
> - 上游 `total` 达到显示上限时只表示“至少这么多”，请结合 `meta.returnedCount`、`meta.hasMore` 和分页结果引用，不要当成精确总数。
> - 失败返回 `code`/`error`/`field`/`allowed`/`hint`/`meta`；`EMPTY_RESULT` 是“查询成功但无数据”，不是服务异常。

### 1. exhibition_bigdata_fuzzy_search
**功能**: 企业关键词模糊查询

根据企业名称、品牌、产品、行业等关键词查询相关企业列表。

**参数**:
- `matchKeyword` (string, 必需): 企业名称、品牌、产品、行业关键词；至少2个字符。
  **不要传纯省市名**（如 `厦门`、`上海`、`宁德`、`福建省`），上游会返回 `21008 参数错误`。按城市找展会请改用 `exhibition_bigdata_exhibition_search` 的 `region` 参数。
- `pageIndex` (integer, 可选): 页码，从1开始，默认1。
- `pageSize` (integer, 可选): 每页返回条数，1-50，默认50；不是分页结束位置。

**返回值**:
- `total`: 上游显示总数。该接口上游把 `total` 封顶为1000；`total=1000` 只表示“至少1000”，见 `meta.totalCapped`/`meta.totalNote`。
- `resultList`: 企业列表，含 `name`、`nameId`、`address`、`foundTime`、`enterpriseType`、`legalRepresentative`、`operStatus`、`regCapitalCoinType`、`regCapitalValue`、`homepage`、`catchReason`。
- `meta`: `pageIndex`/`pageSize`/`returnedCount`/`hasMore`/`totalCapped`/`truncatedFields` 等诊断信息。

**常见错误**:
- `PARAM_INVALID` + `field=matchKeyword`: 关键词是纯省市名或少于2个字符。
- `PARAM_INVALID` + `field=pageSize`: 不在1-50。
- `UPSTREAM_PARAM_INVALID`: 上游 `21008`，按 `hint` 检查关键词/分页。
- `EMPTY_RESULT`: 无匹配企业。

### 2. exhibition_bigdata_exhibition_participation
**功能**: 查询企业参展记录

通过企业名称、统一社会信用代码、企业ID或注册号，返回该企业参加展会的详细信息。

**参数**:
- `matchKeyword` (string, 必需): 企业名称/注册号/统一社会信用代码/企业ID；没有企业全称时先调用 `fuzzy_search` 补全。
- `pageIndex` (integer, 可选): 页码，从1开始，默认1。
- `pageSize` (integer, 可选): 每页返回条数，1-50，默认10；不是分页结束位置。
- `keywordType` (string 枚举, 可选): `name`（企业名称）、`nameId`（企业ID）、`regNumber`（注册号）、`socialCreditCode`（统一社会信用代码）。

**返回值**:
- `total`: 参展记录总数（真实总数，不是分页条数）。
- `resultList`: 参展记录列表，含 `fairName`、`fairBeginTime`、`fairEndTime`、`fairPavilion`、`fairDesc`、`fairLogo`、`isOpen`。
- `meta`: 分页和截断诊断。

### 3. exhibition_bigdata_exhibition_venue_search
**功能**: 搜索展会场馆

按省市地区和可选关键词搜索展会场馆信息。

**参数**:
- `pavilionRegion` (string, 必需): 场馆所在省市，不可多选。推荐 `福建省,厦门市`；直辖市可传 `北京`。
  上游对地区格式敏感：若文档格式返回 `21008`，本工具会自动尝试 `厦门`、`福建`、`福建,厦门` 等变体，并在 `meta.regionFormatUsed`/`meta.triedRegionFormats` 中说明实际使用的格式。
- `matchKeyword` (string, 可选): 场馆名称或简介关键词。
- `pageIndex` (integer, 可选): 页码，从1开始，默认1。
- `pageSize` (integer, 可选): 每页返回条数，1-50，默认10。

**返回值**:
- `total`: 场馆总数。
- `resultList`: 场馆列表，含 `_id`、`pavilionName`、`pavilionAddress`、`pavilionScale`、`pavilionHomepage`、`pavilionContact`、`fairCount`。
- `meta`: 分页、地区格式尝试和截断诊断。

### 4. exhibition_bigdata_exhibition_search
**功能**: 搜索展会

按展会名称/展品范围关键词搜索展会，或按城市/时间筛选展会；也可用于取得下一步查询参展企业所需的展会ID。

**参数**:
- `matchKeyword` (string, 可选): 展会名称或展品范围关键词，至少2个字符；不要只传城市名。按城市检索请用 `region`。
- `region` (string, 可选): 省市地区，例如 `福建省,厦门市` 或 `上海`。
  **上游展会搜索没有地区字段**；本工具会把地区转成 `厦门展览`、`厦门博览会` 等关键词扫描，再按展会名称/展馆名称本地过滤。
  `meta.totalScope=matched_within_scanned_results`，并用 `meta.scannedCount`、`meta.scanPages`、`meta.keywords` 说明覆盖范围。
- `fairBeginTimes` (string, 可选): 开展日期下限，格式 `yyyy-mm-dd`，本地过滤。
- `fairEndTimes` (string, 可选): 开展日期上限，格式 `yyyy-mm-dd`，本地过滤。
- `pageIndex` (integer, 可选): 页码，从1开始，默认1；有本地过滤时表示本地命中结果的页码。
- `pageSize` (integer, 可选): 每页返回条数，1-50，默认50。
- `maxScanPages` (integer, 可选): 本地过滤时每个关键词最多扫描的上游页数，1-20，默认3；越大覆盖越全但调用越多。

**返回值**:
- `total`: 无本地过滤时是上游总数（上游封顶10000）；有本地过滤时是扫描范围内命中数，不是全库总数。
- `resultList`: 展会列表，含 `_id`、`fairName`、`fairBeginTime`、`fairEndTime`、`fairPavilion`、`fairDesc`、`fairLogo`。`fairDesc` 会被截断以控制响应体积。
- `meta`: 分页、过滤口径、扫描页数、上游总数、`totalScope`、`truncatedFields` 等。

**调用示例**:
```json
{"region": "上海", "fairBeginTimes": "2025-01-01", "fairEndTimes": "2025-12-31"}
```
```json
{"region": "福建省,厦门市", "matchKeyword": "医疗器械"}
```
```json
{"matchKeyword": "人工智能", "pageIndex": 1, "pageSize": 20}
```

### 5. exhibition_bigdata_exhibitor_search
**功能**: 筛选参展商

按企业关键词、地区、展会行业、参展时间或参展次数筛选参展商。

**参数**:
- `fairRegion` (string, 可选): 展商所在省市，不可多选，例如 `福建省,厦门市`；直辖市可传 `北京`。
  上游格式敏感时自动尝试变体；本工具还会按企业地址做本地校验，避免上游静默忽略地区。
- `matchKeyword` (string, 可选): 企业名称关键词。上游当前可能静默忽略该参数；本工具会在扫描结果上本地过滤，
  并在 `meta.keywordFilter`、`meta.keywordFilterIneffective` 中明确标注是否生效。
- `fairIndustries` (string, 可选): 单个展会专题，例如 `教育/职业培训/商业`；不可多选。
- `fairBeginTimes` / `fairEndTimes` (string, 可选): 格式 `yyyy-mm-dd`，可只传一侧日期。
  MCP 将日期直接传给对接器，筛选**在该区间内至少参加过一场展会的企业**。
- `fairFilter` (string 枚举, 可选): `5场以下`、`5-10场`、`10-20场`、`20-50场`、`50-100场`、`100场以上`。
  对应上游 `fairCount` 字段；不是返回字段 `fairCount`。
- `pageIndex` (integer, 可选): 页码，从1开始，默认1；仅在关键词/地区本地过滤时表示本地命中结果页码。
- `pageSize` (integer, 可选): 每页返回条数，1-50，默认10；不是分页结束位置。
  响应超过约4.8万字符时会裁剪返回条目，`meta.returnedCount`/`meta.resultListTruncated` 会说明实际返回条数。
- `maxScanPages` (integer, 可选): 关键词/地区本地过滤时最多扫描的上游页数，1-10，默认3。

**返回值**:
- `total`: 无本地过滤时是上游总数（上游封顶100001）；有本地过滤时是扫描范围内命中数。
- `resultList`: 参展商列表，含 `nameId`、`enterpriseInfo`、`fairCount`、`latestFair`、`latestFairBeginTime`、`entityType`。
  `latestFair` / `latestFairBeginTime` 展示企业最近一次参展及其开展日期，不一定在请求区间内。
  例如，企业 2024 年参过展，最近一次参展在 2026 年，仍可命中对接器的 2024 年筛选，且返回的最近参展信息仍是 2026 年。
- `meta`: 分页及筛选口径。传入日期时，`timeFilter=upstream`，`timeRange` 记录查询区间。

**说明**:
- 仅在使用关键词或地区本地过滤时，`total` 为扫描范围内命中数；可增大 `maxScanPages` 扩大覆盖。仅按日期筛选时直接使用对接器分页。
- 若 `meta.keywordFilterIneffective=true`，说明上游可能没有应用关键词，且扫描范围内也没命中；请缩小地区/行业条件或先用 `fuzzy_search` 确认企业全称。

### 6. exhibition_bigdata_exhibition_exhibitors
**功能**: 查询展会参展企业

通过展会ID查询该展会的参展企业列表。需要先调用展会搜索获取展会ID。

**参数**:
- `matchKeyword` (string, 必需): 展会ID，不能为空白字符串；不要传展会名称或企业ID。
- `pageIndex` (integer, 可选): 页码，从1开始，默认1。
- `pageSize` (integer, 可选): 每页返回条数，1-50，默认50。

**返回值**:
- `total`: 参展企业总数。
- `resultList`: 参展企业列表，含 `name`、`nameId`。
- `meta`: 分页和截断诊断。

### 7. exhibition_bigdata_similar_exhibitions
**功能**: 相似展会查询

查询与指定展会同行业或主题相近的相似展会列表。

**参数**:
- `matchKeyword` (必需): 目标展会名称或展会 ID
- `pageIndex` (可选): 页码，从 1 开始，默认 1
- `pageSize` (可选): 每页返回条数，范围 1-50，默认 10

**返回值**:
- `total`: 相似展会数量
- `resultList`: 相似展会列表（含 `_id`、`fairName`、`fairBeginTime`、`fairEndTime`、`fairIndustries`、`fairOrganizers`、`fairCountDown` 等）
- `meta`: 分页与返回条数信息

### 8. exhibition_bigdata_bidding_info
**功能**: 企业招投标信息

查询企业参与的招投标历史记录，返回公告标题、公告类型、招投标角色（招标/中标）、项目地区、标的物及中标/招标单位等信息。

**参数**:
- `matchKeyword` (必需): 匹配关键词 - 企业名称/注册号/统一社会信用代码/企业id
- `pageSize` (可选): 分页大小 - 一页最多获取50条数据
- `keywordType` (可选): 主体类型 - 主体类型枚举（name：企业名称，nameId：企业id，regNumber：注册号，socialCreditCode：统一社会信用代码）
- `pageIndex` (可选): 页码 - 默认从1开始

**返回值**:
- `total`: 招投标记录总数
- `resultList`: 招投标列表（含 `biddingId`、`title`、`infoType`、`role`、`publishDate`、`projectRegion`、`subjectMatterList`、`projectAmount` 等）

## 使用注意事项

1. **企业全称要求**: 调用需要企业全称的接口前，先用 `exhibition_bigdata_fuzzy_search` 补全；模糊搜索的关键词不要只传省市名。
2. **展会ID获取**: 查询展会参展企业需要先通过 `exhibition_bigdata_exhibition_search` 获取展会 `_id`，不能直接传展会名称。
3. **分页参数**: `pageIndex`/`pageSize` 都是整数；`pageSize` 是每页返回条数（1-50），不是结束位置。企业关键词模糊查询、展会搜索和参展企业查询默认每页50条；参展记录、场馆搜索和参展商搜索默认每页10条。连续翻页时请保持 `pageSize` 一致。
4. **按城市查展会**: 不要把城市名塞进 `matchKeyword`。使用 `exhibition_bigdata_exhibition_search` 的 `region` 参数；上游没有地区字段，工具会扫描城市关键词并本地过滤，结果会标注 `totalScope=matched_within_scanned_results`。
5. **total 上限**: 企业模糊查询的 `total` 上游封顶1000，展会搜索封顶10000，参展商搜索封顶100001。达到上限时只代表“至少这么多”；请引用 `meta.returnedCount` 并按页继续查询。无本地过滤时看 `meta.totalCapped`；参展商搜索有本地过滤时看 `meta.upstreamTotalCapped`（此时 `total` 是扫描范围内命中数）。
6. **错误码**: `PARAM_INVALID`（本地参数，含 `field`/`allowed`）、`EMPTY_RESULT`（无数据，不是错误）、`UPSTREAM_PARAM_INVALID`（上游21008）、`UPSTREAM_ERROR`（上游5xxxx，已重试）、`NETWORK_ERROR`（网络超时，已重试）、`PERMISSION_DENIED`（HTTP 401/403，凭证或产品权限不足）、`PRODUCT_UNAVAILABLE`（产品未开通/不存在）、`HTTP_ERROR`（其他HTTP状态异常）。
7. **超时与重试**: 单次上游 HTTP 超时30秒；对 5xx/429、网络超时和上游 `5xxxx/请求异常` 最多尝试3次（含首次请求）。持续失败时请携带错误中的 `meta.upstreamRequestId` 反馈。

## 使用提问示例

### exhibition_bigdata_fuzzy_search (企业关键词模糊搜索)
1. 帮我查找包含"华为"关键词的参展企业信息
2. 搜索与"医疗器械"相关的企业列表
3. 查询名称中包含"广交会"的参展公司

### exhibition_bigdata_exhibition_participation (企业参展记录查询)
1. 华为参加过哪些展会？
2. 查询腾讯科技有限公司的参展历史
3. 字节跳动参加过什么展会？

### exhibition_bigdata_exhibition_venue_search (展会场馆搜索)
1. 上海有哪些展会场馆？
2. 查询广州的展会场馆信息
3. 北京国家会议中心附近有哪些场馆？

### exhibition_bigdata_exhibition_search (展会搜索)
1. 搜索"进博会"相关的展会
2. 有哪些关于人工智能的展会？
3. 查询2025年上海的展会（使用 `region="上海"` + `fairBeginTimes`/`fairEndTimes`）

### exhibition_bigdata_exhibitor_search (参展商筛选)
1. 深圳有哪些教育行业的参展商？
2. 查询 2024 至 2025 年间至少参展一次的企业（`fairBeginTimes="2024-01-01"`、`fairEndTimes="2025-12-31"`）。
3. 筛选广州地区医疗器械行业的参展商

### exhibition_bigdata_exhibition_exhibitors (展会参展企业查询)
1. 进博会有哪些企业参展？
2. 查询CES 2025的参展企业名单
3. 广交会的参展企业有哪些？

### exhibition_bigdata_similar_exhibitions (相似展会查询)
1. 查询与中国国际进口博览会同主题的相似展会列表

## 测试验证

```bash
python -m py_compile server/mcp_server.py
python -m unittest discover -s tests -v
```

测试覆盖参数校验、分页边界、签名、上游异常和MCP工具注册；测试中的上游HTTP请求均使用模拟数据，不读取真实凭证。
