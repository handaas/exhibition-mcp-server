"""展会工具的离线回归测试；不读取真实凭据或访问上游 API。"""

import asyncio
import importlib.util
import json
import os
from hashlib import md5
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch

import requests


SERVER_PATH = Path(__file__).resolve().parents[1] / "server" / "mcp_server.py"
TOOL_NAME = "exhibition_bigdata_exhibition_exhibitors"
PRODUCT_ID = "66a2684651cde0f1e3aeff5a"
TEST_ENV = {
    "INTEGRATOR_ID": "test-integrator",
    "SECRET_ID": "test-secret-id",
    "SECRET_KEY": "test-secret-key",
}

TOOL_MINIMAL_ARGS = {
    "exhibition_bigdata_fuzzy_search": {"matchKeyword": "科技"},
    "exhibition_bigdata_exhibition_participation": {"matchKeyword": "测试企业"},
    "exhibition_bigdata_exhibition_venue_search": {"pavilionRegion": "上海"},
    "exhibition_bigdata_exhibition_search": {"matchKeyword": "展会"},
    "exhibition_bigdata_exhibitor_search": {},
    "exhibition_bigdata_exhibition_exhibitors": {"matchKeyword": "test-fair"},
    "exhibition_bigdata_similar_exhibitions": {"matchKeyword": "工业博览会"},
}


def load_server():
    spec = importlib.util.spec_from_file_location("exhibition_test_server", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, TEST_ENV), patch("dotenv.load_dotenv"):
        spec.loader.exec_module(module)
    return module


server = load_server()


def call_tool(name, arguments):
    result = asyncio.run(server.mcp.call_tool(name, arguments))
    content = result[0] if isinstance(result, tuple) else result
    return json.loads(content[0].text)


def ok_result(items=None, total=None):
    items = items if items is not None else []
    return {"total": len(items) if total is None else total, "resultList": items}


class SchemaTests(unittest.TestCase):
    def test_all_tools_registered(self):
        tools = asyncio.run(server.mcp.list_tools())
        self.assertEqual({tool.name for tool in tools}, set(TOOL_MINIMAL_ARGS))

    def test_pagination_schema_is_integer_and_explained(self):
        tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
        for name, tool in tools.items():
            with self.subTest(tool=name):
                properties = tool.inputSchema["properties"]
                self.assertEqual(properties["pageIndex"]["type"], "integer")
                self.assertEqual(properties["pageSize"]["type"], "integer")
                self.assertIn("页码", properties["pageIndex"]["description"])
                self.assertIn("每页返回条数", properties["pageSize"]["description"])
                self.assertIn("不是结束位置", properties["pageSize"]["description"])
                self.assertEqual(properties["pageSize"]["maximum"], 50)
                self.assertEqual(properties["pageIndex"]["minimum"], 1)

    def test_docstring_request_section_contains_no_response_fields(self):
        for name in TOOL_MINIMAL_ARGS:
            doc = getattr(server, name).__doc__
            request_section = doc.split("请求参数:")[1].split("返回:")[0]
            with self.subTest(tool=name):
                self.assertNotIn("total", request_section)
                self.assertNotIn("resultList", request_section)
                self.assertIn("pageIndex (integer", request_section)
                self.assertIn("pageSize (integer", request_section)

    def test_region_and_time_filters_are_discoverable(self):
        tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
        fair_properties = tools["exhibition_bigdata_exhibition_search"].inputSchema["properties"]
        self.assertIn("region", fair_properties)
        self.assertIn("fairBeginTimes", fair_properties)
        self.assertIn("fairEndTimes", fair_properties)
        self.assertIn("maxScanPages", fair_properties)

    def test_fair_filter_enum_and_description(self):
        tool = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}[
            "exhibition_bigdata_exhibitor_search"
        ]
        fair_filter = tool.inputSchema["properties"]["fairFilter"]
        self.assertEqual(
            fair_filter["enum"],
            ["5场以下", "5-10场", "10-20场", "20-50场", "50-100场", "100场以上"],
        )
        self.assertIn("fairCount", fair_filter["description"])

    def test_fuzzy_search_warns_about_region_keywords(self):
        tool = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}[
            "exhibition_bigdata_fuzzy_search"
        ]
        description = tool.inputSchema["properties"]["matchKeyword"]["description"]
        self.assertIn("纯省市名", description)


class PaginationTests(unittest.TestCase):
    def test_invalid_page_index_never_calls_api(self):
        for name, arguments in TOOL_MINIMAL_ARGS.items():
            for page_index in (0, -1, 1.5, "abc", True):
                with self.subTest(tool=name, page_index=page_index), patch.object(server, "call_api") as api:
                    result = getattr(server, name)(**{**arguments, "pageIndex": page_index})
                    self.assertEqual(result["code"], "PARAM_INVALID")
                    self.assertEqual(result["field"], "pageIndex")
                    self.assertIn("allowed", result)
                    api.assert_not_called()

    def test_invalid_page_size_never_calls_api(self):
        for name, arguments in TOOL_MINIMAL_ARGS.items():
            for page_size in (0, -1, 51, 1.5, "abc", True):
                with self.subTest(tool=name, page_size=page_size), patch.object(server, "call_api") as api:
                    result = getattr(server, name)(**{**arguments, "pageSize": page_size})
                    self.assertEqual(result["code"], "PARAM_INVALID")
                    self.assertEqual(result["field"], "pageSize")
                    self.assertIn("1-50", result["allowed"])
                    api.assert_not_called()

    def test_numeric_strings_are_coerced_and_forwarded_as_integers(self):
        for name, arguments in TOOL_MINIMAL_ARGS.items():
            with self.subTest(tool=name), patch.object(server, "call_api", return_value=ok_result()) as api:
                getattr(server, name)(**{**arguments, "pageIndex": "2", "pageSize": "10"})
                params = api.call_args.args[1]
                self.assertEqual(params["pageIndex"], 2)
                self.assertEqual(params["pageSize"], 10)
                self.assertIsInstance(params["pageIndex"], int)
                self.assertIsInstance(params["pageSize"], int)

    def test_page_size_50_is_accepted(self):
        for name, arguments in TOOL_MINIMAL_ARGS.items():
            with self.subTest(tool=name), patch.object(server, "call_api", return_value=ok_result()) as api:
                result = getattr(server, name)(**{**arguments, "pageSize": 50})
                self.assertNotEqual(result.get("code"), "PARAM_INVALID")
                self.assertEqual(api.call_args.args[1]["pageSize"], 50)


class ApiTests(unittest.TestCase):
    def test_signed_form_and_timeout(self):
        params = {"matchKeyword": "测试展会", "pageIndex": 1, "pageSize": 50}
        expected = {"total": 0, "resultList": []}
        response = Mock(status_code=200)
        response.json.return_value = {"data": expected}
        with patch.object(server.requests, "post", return_value=response) as post:
            self.assertIs(server.call_api(PRODUCT_ID, params), expected)
        form = {
            "product_id": PRODUCT_ID,
            "secret_id": TEST_ENV["SECRET_ID"],
            "params": json.dumps(params, ensure_ascii=False),
        }
        sign_source = "".join(str(form[key]) for key in sorted(form)) + TEST_ENV["SECRET_KEY"]
        form["signature"] = md5(sign_source.encode("utf-8")).hexdigest()
        post.assert_called_once_with(
            "https://console.handaas.com/api/v1/integrator/call_api/test-integrator",
            data=form,
            timeout=30,
        )

    def test_missing_credentials_skip_http(self):
        for name in TEST_ENV:
            with self.subTest(name=name), patch.object(server, name, None), patch.object(server.requests, "post") as post:
                result = server.call_api(PRODUCT_ID, {})
                self.assertEqual(result["code"], "CONFIG_ERROR")
                self.assertEqual(result["field"], name)
                post.assert_not_called()

    def test_missing_product_skips_http(self):
        with patch.object(server.requests, "post") as post:
            result = server.call_api("", {})
            self.assertEqual(result["code"], "CONFIG_ERROR")
            self.assertEqual(result["field"], "product_id")
            post.assert_not_called()

    def test_upstream_21008_is_classified_with_request_fields(self):
        response = Mock(status_code=200)
        response.json.return_value = {
            "code": "21008",
            "msgCN": "参数错误",
            "reqInfo": {"reqId": "req-123"},
        }
        params = {"matchKeyword": "宁德", "pageIndex": 1, "pageSize": 10}
        with patch.object(server.requests, "post", return_value=response):
            result = server.call_api(PRODUCT_ID, params)
        self.assertEqual(result["code"], "UPSTREAM_PARAM_INVALID")
        self.assertEqual(result["meta"]["upstreamCode"], "21008")
        self.assertEqual(result["meta"]["upstreamRequestId"], "req-123")
        self.assertEqual(result["meta"]["requestParams"], params)
        self.assertIn("matchKeyword", result["hint"])

    def test_upstream_11014_is_product_unavailable(self):
        response = Mock(status_code=200)
        response.json.return_value = {"code": "11014", "msgCN": "产品不存在"}
        with patch.object(server.requests, "post", return_value=response):
            result = server.call_api(PRODUCT_ID, {})
        self.assertEqual(result["code"], "PRODUCT_UNAVAILABLE")
        self.assertIn("产品", result["error"])

    def test_empty_codes_are_success_semantics(self):
        for code in ("10001", "10002"):
            with self.subTest(code=code):
                response = Mock(status_code=200)
                response.json.return_value = {"code": code, "msgCN": "查询数据为空"}
                with patch.object(server.requests, "post", return_value=response):
                    result = server.call_api(PRODUCT_ID, {})
                self.assertEqual(result["code"], "EMPTY_RESULT")
                self.assertEqual(result["total"], 0)
                self.assertEqual(result["resultList"], [])
                self.assertNotIn("error", result)
                self.assertTrue(result["meta"]["empty"])

    def test_51000_is_retried_then_succeeds(self):
        failed = Mock(status_code=200)
        failed.json.return_value = {"code": "51000", "msgCN": "请求异常"}
        succeeded = Mock(status_code=200)
        succeeded.json.return_value = {"data": {"total": 1, "resultList": [{"name": "A"}]}}
        with patch.object(server.requests, "post", side_effect=[failed, succeeded]) as post, patch.object(server.time, "sleep") as sleep:
            result = server.call_api(PRODUCT_ID, {"matchKeyword": "科技"})
        self.assertEqual(result["total"], 1)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(sleep.call_count, 1)

    def test_http_500_is_retried_then_succeeds(self):
        failed = Mock(status_code=500)
        succeeded = Mock(status_code=200)
        succeeded.json.return_value = {"data": {"total": 1, "resultList": []}}
        with patch.object(server.requests, "post", side_effect=[failed, succeeded]) as post, patch.object(server.time, "sleep"):
            result = server.call_api(PRODUCT_ID, {})
        self.assertEqual(result["total"], 1)
        self.assertEqual(post.call_count, 2)

    def test_timeout_is_retried_then_succeeds(self):
        succeeded = Mock(status_code=200)
        succeeded.json.return_value = {"data": {"total": 0, "resultList": []}}
        with patch.object(server.requests, "post", side_effect=[requests.Timeout("x"), succeeded]) as post, patch.object(server.time, "sleep"):
            result = server.call_api(PRODUCT_ID, {})
        self.assertEqual(result["total"], 0)
        self.assertEqual(post.call_count, 2)

    def test_http_403_is_not_retried(self):
        with patch.object(server.requests, "post", return_value=Mock(status_code=403)) as post:
            result = server.call_api(PRODUCT_ID, {})
        self.assertEqual(result["code"], "PERMISSION_DENIED")
        self.assertFalse(result.get("retryable", False))
        self.assertEqual(post.call_count, 1)

    def test_http_500_exhausts_retries(self):
        with patch.object(server.requests, "post", return_value=Mock(status_code=500)) as post, patch.object(server.time, "sleep"):
            result = server.call_api(PRODUCT_ID, {})
        self.assertEqual(result["code"], "HTTP_ERROR")
        self.assertTrue(result["retryable"])
        self.assertEqual(post.call_count, 3)

    def test_non_json_response_is_classified(self):
        response = Mock(status_code=200)
        response.json.side_effect = ValueError("invalid JSON")
        with patch.object(server.requests, "post", return_value=response), patch.object(server.time, "sleep"):
            result = server.call_api(PRODUCT_ID, {})
        self.assertEqual(result["code"], "UPSTREAM_INVALID_RESPONSE")

    def test_business_error_text_is_classified(self):
        response = Mock(status_code=200)
        response.json.return_value = {"msgCN": "无查询权限"}
        with patch.object(server.requests, "post", return_value=response):
            result = server.call_api(PRODUCT_ID, {})
        self.assertEqual(result["code"], "UPSTREAM_ERROR")
        self.assertEqual(result["error"], "无查询权限")

    def test_legacy_list_data_is_preserved(self):
        response = Mock(status_code=200)
        expected = [{"name": "测试企业"}]
        response.json.return_value = {"data": expected}
        with patch.object(server.requests, "post", return_value=response):
            self.assertIs(server.call_api(PRODUCT_ID, {}), expected)


class FuzzySearchTests(unittest.TestCase):
    def test_pagination_and_total_cap_metadata(self):
        with patch.object(server, "call_api", return_value=ok_result([{"name": "A"}] * 10, total=1000)) as api:
            result = server.exhibition_bigdata_fuzzy_search("科技", pageIndex=2, pageSize=10)
        api.assert_called_once_with(
            "675cea1f0e009a9ea37edaa1",
            {"matchKeyword": "科技", "pageIndex": 2, "pageSize": 10},
        )
        self.assertEqual(result["total"], 1000)
        self.assertTrue(result["meta"]["totalCapped"])
        self.assertIn("不代表精确总数", result["meta"]["totalNote"])
        self.assertEqual(result["meta"]["returnedCount"], 10)
        self.assertTrue(result["meta"]["hasMore"])

    def test_total_below_cap_is_not_flagged(self):
        with patch.object(server, "call_api", return_value=ok_result([{"name": "A"}], total=3)):
            result = server.exhibition_bigdata_fuzzy_search("科技")
        self.assertNotIn("totalCapped", result["meta"])
        self.assertFalse(result["meta"]["hasMore"])

    def test_region_only_keyword_is_rejected_locally(self):
        for keyword in ("厦门", "上海", "宁德", "福建省", "厦门市"):
            with self.subTest(keyword=keyword), patch.object(server, "call_api") as api:
                result = server.exhibition_bigdata_fuzzy_search(keyword)
                self.assertEqual(result["code"], "PARAM_INVALID")
                self.assertEqual(result["field"], "matchKeyword")
                self.assertIn("region", result["hint"])
                api.assert_not_called()

    def test_upstream_21008_gets_actionable_hint(self):
        error = server._error(
            "UPSTREAM_PARAM_INVALID",
            "上游拒绝了请求参数",
            upstream_code="21008",
        )
        with patch.object(server, "call_api", return_value=error):
            result = server.exhibition_bigdata_fuzzy_search("科技")
        self.assertEqual(result["code"], "UPSTREAM_PARAM_INVALID")
        self.assertIn("纯省市名", result["hint"])

    def test_empty_result_is_not_an_error(self):
        with patch.object(server, "call_api", return_value=server._empty_result("查询数据为空", upstream_code="10001")):
            result = server.exhibition_bigdata_fuzzy_search("科技")
        self.assertEqual(result["code"], "EMPTY_RESULT")
        self.assertEqual(result["total"], 0)
        self.assertNotIn("error", result)

    def test_long_catch_reason_is_trimmed(self):
        items = [
            {
                "name": f"企业{i}",
                "catchReason": {"patentNameList": [f"专利{i}-{j}" for j in range(50)]},
            }
            for i in range(50)
        ]
        items[0]["catchReason"]["patentNameList"] = ["很长" * 500] * 50
        with patch.object(server, "call_api", return_value=ok_result(items, total=1000)):
            result = server.exhibition_bigdata_fuzzy_search("科技", pageSize=50)
        self.assertIn("truncatedFields", result["meta"])
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), 48_000)
        for item in result["resultList"]:
            self.assertLessEqual(len(item["catchReason"]["patentNameList"]), 10)


class FairSearchTests(unittest.TestCase):
    def test_single_call_path_forwards_keyword_and_pagination(self):
        items = [{
            "_id": "fair-1",
            "fairName": "测试展会",
            "fairPavilion": "上海新国际博览中心",
            "fairBeginTime": "2025-01-01",
            "fairEndTime": "2025-01-03",
            "fairDesc": "长" * 1000,
        }]
        with patch.object(server, "call_api", return_value=ok_result(items, total=1)) as api:
            result = server.exhibition_bigdata_exhibition_search("展会", pageIndex=2, pageSize=10)
        api.assert_called_once_with(
            "66a0f6ca477cbe5f7605973f",
            {"matchKeyword": "展会", "pageIndex": 2, "pageSize": 10},
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual(len(result["resultList"][0]["fairDesc"]), 241)
        self.assertIn("fairDesc", result["meta"]["truncatedFields"])

    def test_city_only_keyword_is_rejected_with_region_hint(self):
        for keyword in ("上海", "厦门", "宁德"):
            with self.subTest(keyword=keyword), patch.object(server, "call_api") as api:
                result = server.exhibition_bigdata_exhibition_search(keyword)
                self.assertEqual(result["code"], "PARAM_INVALID")
                self.assertEqual(result["field"], "matchKeyword")
                self.assertIn("region", result["hint"])
                api.assert_not_called()

    def test_no_arguments_is_rejected(self):
        with patch.object(server, "call_api") as api:
            result = server.exhibition_bigdata_exhibition_search()
        self.assertEqual(result["code"], "PARAM_INVALID")
        api.assert_not_called()

    def test_region_scans_city_keywords_and_filters_locally(self):
        def fake_call(product_id, params):
            keyword = params["matchKeyword"]
            if keyword == "上海展览":
                return ok_result([
                    {
                        "_id": "sh-1",
                        "fairName": "2025上海国际智能制造展",
                        "fairPavilion": "上海新国际博览中心",
                        "fairBeginTime": "2025-03-01",
                        "fairEndTime": "2025-03-03",
                    },
                    {
                        "_id": "nj-1",
                        "fairName": "2025南京国际智能制造展",
                        "fairPavilion": "南京国际博览中心",
                        "fairBeginTime": "2025-04-01",
                        "fairEndTime": "2025-04-03",
                    },
                ], total=2)
            if keyword == "上海博览会":
                return ok_result([
                    {
                        "_id": "sh-2",
                        "fairName": "2025上海国际博览会",
                        "fairPavilion": "国家会展中心（上海）",
                        "fairBeginTime": "2025-05-01",
                        "fairEndTime": "2025-05-03",
                    },
                ], total=1)
            return server._empty_result("查询数据为空", upstream_code="10001")

        with patch.object(server, "call_api", side_effect=fake_call) as api:
            result = server.exhibition_bigdata_exhibition_search(
                region="上海",
                fairBeginTimes="2025-01-01",
                fairEndTimes="2025-12-31",
                pageIndex=1,
                pageSize=10,
            )
        self.assertEqual(result["total"], 2)
        self.assertEqual({item["_id"] for item in result["resultList"]}, {"sh-1", "sh-2"})
        self.assertEqual(result["meta"]["totalScope"], "matched_within_scanned_results")
        self.assertEqual(result["meta"]["regionFilter"], "local")
        self.assertEqual(result["meta"]["timeFilter"], "local")
        self.assertEqual(result["meta"]["keywords"], ["2025上海", "上海展览", "上海博览会"])
        self.assertEqual(api.call_count, 3)

    def test_region_filters_out_other_cities_and_dates(self):
        items = [
            {
                "_id": "in-range",
                "fairName": "2025上海国际展",
                "fairPavilion": "上海新国际博览中心",
                "fairBeginTime": "2025-06-01",
                "fairEndTime": "2025-06-03",
            },
            {
                "_id": "wrong-city",
                "fairName": "2025南京国际展",
                "fairPavilion": "南京国际博览中心",
                "fairBeginTime": "2025-06-01",
                "fairEndTime": "2025-06-03",
            },
            {
                "_id": "wrong-year",
                "fairName": "2024上海国际展",
                "fairPavilion": "上海新国际博览中心",
                "fairBeginTime": "2024-06-01",
                "fairEndTime": "2024-06-03",
            },
        ]
        with patch.object(server, "call_api", return_value=ok_result(items, total=3)):
            result = server.exhibition_bigdata_exhibition_search(
                region="上海",
                fairBeginTimes="2025-01-01",
                fairEndTimes="2025-12-31",
            )
        self.assertEqual([item["_id"] for item in result["resultList"]], ["in-range"])

    def test_province_city_filter_prefers_city(self):
        items = [
            {
                "_id": "xiamen",
                "fairName": "2025厦门国际展",
                "fairPavilion": "厦门国际博览中心",
                "fairBeginTime": "2025-06-01",
                "fairEndTime": "2025-06-03",
            },
            {
                "_id": "fuzhou",
                "fairName": "2025福建福州国际展",
                "fairPavilion": "福州海峡国际会展中心",
                "fairBeginTime": "2025-06-01",
                "fairEndTime": "2025-06-03",
            },
        ]
        with patch.object(server, "call_api", return_value=ok_result(items, total=2)):
            result = server.exhibition_bigdata_exhibition_search(region="福建省,厦门市")
        self.assertEqual([item["_id"] for item in result["resultList"]], ["xiamen"])

    def test_region_empty_result_is_empty_not_error(self):
        with patch.object(server, "call_api", return_value=server._empty_result("查询数据为空")):
            result = server.exhibition_bigdata_exhibition_search(region="上海")
        self.assertEqual(result["code"], "EMPTY_RESULT")
        self.assertEqual(result["total"], 0)
        self.assertNotIn("error", result)

    def test_partial_error_with_matches_is_reported(self):
        def fake_call(product_id, params):
            if params["matchKeyword"] == "2025上海":
                return server._error("UPSTREAM_PARAM_INVALID", "参数错误", upstream_code="21008")
            return ok_result([{
                "_id": "sh-1",
                "fairName": "2025上海国际展",
                "fairPavilion": "上海新国际博览中心",
                "fairBeginTime": "2025-06-01",
                "fairEndTime": "2025-06-03",
            }])

        with patch.object(server, "call_api", side_effect=fake_call):
            result = server.exhibition_bigdata_exhibition_search(
                region="上海",
                fairBeginTimes="2025-01-01",
                fairEndTimes="2025-12-31",
            )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["meta"]["partialErrors"][0]["code"], "UPSTREAM_PARAM_INVALID")

    def test_invalid_date_and_scan_pages(self):
        for arguments in (
            {"region": "上海", "fairBeginTimes": "2025-13-40"},
            {"region": "上海", "fairBeginTimes": "2025-02-01", "fairEndTimes": "2025-01-01"},
            {"region": "上海", "maxScanPages": 0},
            {"region": "上海", "maxScanPages": 21},
        ):
            with self.subTest(arguments=arguments), patch.object(server, "call_api") as api:
                result = server.exhibition_bigdata_exhibition_search(**arguments)
                self.assertEqual(result["code"], "PARAM_INVALID")
                api.assert_not_called()

    def test_local_pagination_empty_page(self):
        items = [
            {
                "_id": f"sh-{i}",
                "fairName": f"2025上海国际展{i}",
                "fairPavilion": "上海新国际博览中心",
                "fairBeginTime": "2025-06-01",
                "fairEndTime": "2025-06-03",
            }
            for i in range(3)
        ]
        with patch.object(server, "call_api", return_value=ok_result(items, total=3)):
            result = server.exhibition_bigdata_exhibition_search(
                region="上海",
                fairBeginTimes="2025-01-01",
                fairEndTimes="2025-12-31",
                pageIndex=2,
                pageSize=10,
            )
        self.assertEqual(result["code"], "EMPTY_PAGE")
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["resultList"], [])


class VenueSearchTests(unittest.TestCase):
    def test_documented_region_is_used_first(self):
        with patch.object(server, "call_api", return_value=ok_result([], total=0)) as api:
            result = server.exhibition_bigdata_exhibition_venue_search("福建省,厦门市")
        self.assertEqual(api.call_args.args[1]["pavilionRegion"], "福建省,厦门市")
        self.assertEqual(result["meta"]["regionFormatUsed"], "福建省,厦门市")

    def test_municipality_is_normalized_first(self):
        with patch.object(server, "call_api", return_value=ok_result([], total=0)) as api:
            server.exhibition_bigdata_exhibition_venue_search("北京市")
        self.assertEqual(api.call_args.args[1]["pavilionRegion"], "北京")

    def test_region_format_fallback_on_21008(self):
        param_error = server._error("UPSTREAM_PARAM_INVALID", "参数错误", upstream_code="21008")
        with patch.object(server, "call_api", side_effect=[param_error, ok_result([], total=0)]) as api:
            result = server.exhibition_bigdata_exhibition_venue_search("福建省,厦门市")
        self.assertEqual(api.call_count, 2)
        self.assertEqual(result["meta"]["triedRegionFormats"], ["福建省,厦门市", "厦门市"])
        self.assertEqual(result["meta"]["regionFormatUsed"], "厦门市")

    def test_server_error_also_tries_region_variants(self):
        server_error = server._error("UPSTREAM_ERROR", "请求异常", upstream_code="51000", retryable=True)
        with patch.object(server, "call_api", return_value=server_error) as api:
            result = server.exhibition_bigdata_exhibition_venue_search("福建省,厦门市")
        self.assertEqual(api.call_count, 7)
        self.assertEqual(result["code"], "UPSTREAM_ERROR")
        self.assertEqual(len(result["meta"]["triedRegionFormats"]), 7)


class ParticipationTests(unittest.TestCase):
    def test_keyword_type_enum_is_validated_locally(self):
        with patch.object(server, "call_api") as api:
            result = server.exhibition_bigdata_exhibition_participation("企业", keywordType="unknown")
        self.assertEqual(result["code"], "PARAM_INVALID")
        self.assertEqual(result["field"], "keywordType")
        api.assert_not_called()

    def test_explicit_pagination_is_forwarded(self):
        with patch.object(server, "call_api", return_value=ok_result()) as api:
            server.exhibition_bigdata_exhibition_participation(
                "企业", pageIndex=3, pageSize=20, keywordType="name"
            )
        self.assertEqual(api.call_args.args[1], {
            "matchKeyword": "企业",
            "pageIndex": 3,
            "pageSize": 20,
            "keywordType": "name",
        })


class ExhibitorsToolTests(unittest.TestCase):
    def call_tool(self, **arguments):
        return getattr(server, TOOL_NAME)(**arguments)

    def test_defaults_match_document(self):
        expected = {"total": 1, "resultList": [{"name": "测试参展企业", "nameId": "test-company"}]}
        with patch.object(server, "call_api", return_value=expected) as api:
            result = self.call_tool(matchKeyword="test-fair")
        api.assert_called_once_with(PRODUCT_ID, {
            "matchKeyword": "test-fair", "pageIndex": 1, "pageSize": 50,
        })
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["resultList"], expected["resultList"])
        self.assertIn("meta", result)

    def test_explicit_pagination_and_whitespace(self):
        with patch.object(server, "call_api", return_value={}) as api:
            self.call_tool(matchKeyword="  test-fair  ", pageIndex=3, pageSize=20)
        api.assert_called_once_with(PRODUCT_ID, {
            "matchKeyword": "test-fair", "pageIndex": 3, "pageSize": 20,
        })

    def test_pagination_boundaries(self):
        for page_size in (1, 50):
            with self.subTest(page_size=page_size), patch.object(server, "call_api", return_value={}):
                self.assertNotEqual(self.call_tool(matchKeyword="test-fair", pageIndex=1, pageSize=page_size).get("code"), "PARAM_INVALID")

    def test_invalid_id_never_calls_api(self):
        for keyword in ("", " \t\n ", None, 123, True):
            with self.subTest(keyword=keyword), patch.object(server, "call_api") as api:
                result = self.call_tool(matchKeyword=keyword)
                self.assertIn("error", result)
                api.assert_not_called()

    def test_invalid_page_index_never_calls_api(self):
        for page_index in (0, -1, 1.5, "abc", None, True):
            with self.subTest(page_index=page_index), patch.object(server, "call_api") as api:
                result = self.call_tool(matchKeyword="test-fair", pageIndex=page_index)
                self.assertIn("error", result)
                api.assert_not_called()

    def test_invalid_page_size_never_calls_api(self):
        for page_size in (0, -1, 51, 1.5, "abc", None, True):
            with self.subTest(page_size=page_size), patch.object(server, "call_api") as api:
                result = self.call_tool(matchKeyword="test-fair", pageSize=page_size)
                self.assertIn("error", result)
                api.assert_not_called()

    def test_legacy_error_text_is_normalized(self):
        with patch.object(server, "call_api", return_value="无查询权限"):
            result = self.call_tool(matchKeyword="test-fair")
        self.assertEqual(result["code"], "UPSTREAM_ERROR")
        self.assertEqual(result["error"], "无查询权限")

    def test_mcp_invocation_returns_json(self):
        expected = {"total": 1, "resultList": [{"name": "测试企业", "nameId": "test-company"}]}
        with patch.object(server, "call_api", return_value=expected):
            payload = call_tool(TOOL_NAME, {"matchKeyword": "test-fair"})
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["resultList"], expected["resultList"])
        self.assertEqual(payload["meta"]["pageIndex"], 1)

    def test_mcp_upstream_error_keeps_dictionary_contract(self):
        response = Mock(status_code=403)
        with patch.object(server.requests, "post", return_value=response):
            payload = call_tool(TOOL_NAME, {"matchKeyword": "test-fair"})
        self.assertEqual(payload["code"], "PERMISSION_DENIED")
        self.assertIn("error", payload)


class ExhibitorSearchTests(unittest.TestCase):
    def test_no_filters_uses_upstream_pagination_and_marks_total_cap(self):
        items = [{"nameId": "1", "enterpriseInfo": {"name": "A"}}]
        with patch.object(server, "call_api", return_value=ok_result(items, total=100001)) as api:
            result = server.exhibition_bigdata_exhibitor_search(
                fairIndustries="教育/职业培训/商业",
                fairFilter="10-20场",
                pageIndex=2,
                pageSize=10,
            )
        self.assertEqual(api.call_args.args[1], {
            "fairIndustries": "教育/职业培训/商业",
            "fairCount": "10-20场",
            "pageIndex": 2,
            "pageSize": 10,
        })
        self.assertEqual(result["total"], 100001)
        self.assertTrue(result["meta"]["totalCapped"])

    def test_invalid_fair_filter_is_rejected(self):
        with patch.object(server, "call_api") as api:
            result = server.exhibition_bigdata_exhibitor_search(fairFilter="10场")
        self.assertEqual(result["code"], "PARAM_INVALID")
        self.assertEqual(result["field"], "fairFilter")
        self.assertIn("10-20场", result["allowed"])
        api.assert_not_called()

    def test_keyword_is_forwarded_and_filtered_locally(self):
        items = [
            {"nameId": "1", "enterpriseInfo": {"name": "山东新华医疗器械股份有限公司"}},
            {"nameId": "2", "enterpriseInfo": {"name": "江西川泰电线有限公司"}},
        ]
        with patch.object(server, "call_api", return_value=ok_result(items, total=100001)) as api:
            result = server.exhibition_bigdata_exhibitor_search(
                matchKeyword="新华医疗", pageIndex=1, pageSize=10, maxScanPages=1
            )
        self.assertEqual(api.call_args.args[1]["matchKeyword"], "新华医疗")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["resultList"][0]["nameId"], "1")
        self.assertEqual(result["meta"]["keywordFilter"], "local")
        self.assertTrue(result["meta"]["upstreamTotalCapped"])
        self.assertNotIn("totalCapped", result["meta"])

    def test_keyword_no_match_reports_filter_ineffective(self):
        items = [{"nameId": "1", "enterpriseInfo": {"name": "江西川泰电线有限公司"}}]
        with patch.object(server, "call_api", return_value=ok_result(items, total=100001)):
            result = server.exhibition_bigdata_exhibitor_search(
                matchKeyword="新华医疗", pageIndex=1, pageSize=10, maxScanPages=1
            )
        self.assertEqual(result["code"], "EMPTY_RESULT")
        self.assertTrue(result["meta"]["keywordFilterIneffective"])
        self.assertIn("maxScanPages", result["meta"]["hint"])

    def test_date_window_uses_gateway_pagination_and_preserves_latest_fair(self):
        exhibitor = {
            "nameId": "1",
            "latestFairBeginTime": "2026-05-01",
            "latestFair": [{"fairBeginTime": "2026-05-01"}],
        }
        arguments = {
            "fairBeginTimes": "2024-01-01",
            "fairEndTimes": "2025-12-31",
            "pageIndex": 2,
            "pageSize": 2,
        }
        response = Mock(status_code=200)
        response.json.return_value = {"code": "10000", "data": ok_result([exhibitor], total=3)}
        with patch.object(server.requests, "post", return_value=response) as post:
            result = call_tool("exhibition_bigdata_exhibitor_search", arguments)
        post.assert_called_once()
        self.assertEqual(json.loads(post.call_args.kwargs["data"]["params"]), arguments)
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["resultList"], [exhibitor])
        self.assertEqual(result["meta"]["timeFilter"], "upstream")

    def test_region_local_filter_prefers_city(self):
        items = [
            {"nameId": "xiamen", "enterpriseInfo": {"name": "A", "address": {"province": "福建省", "city": "厦门市"}}},
            {"nameId": "fuzhou", "enterpriseInfo": {"name": "B", "address": {"province": "福建省", "city": "福州市"}}},
        ]
        with patch.object(server, "call_api", return_value=ok_result(items, total=2)):
            result = server.exhibition_bigdata_exhibitor_search(
                fairRegion="福建省,厦门市", pageIndex=1, pageSize=10, maxScanPages=1
            )
        self.assertEqual([item["nameId"] for item in result["resultList"]], ["xiamen"])

    def test_date_bound_is_forwarded_on_each_keyword_scan_page(self):
        first_page = [
            {"nameId": f"other-{i}", "enterpriseInfo": {"name": "无关企业"}}
            for i in range(50)
        ]
        match = {
            "nameId": "xinhua",
            "enterpriseInfo": {"name": "新华医疗"},
            "latestFairBeginTime": "2026-05-01",
        }
        with patch.object(server, "call_api", side_effect=[
            ok_result(first_page, total=51),
            ok_result([match], total=51),
        ]) as api:
            result = server.exhibition_bigdata_exhibitor_search(
                matchKeyword="新华医疗", fairEndTimes="2025-12-31", maxScanPages=2,
            )
        requests = [call.args[1] for call in api.call_args_list]
        self.assertEqual(
            [(params.get("fairEndTimes"), params["pageIndex"]) for params in requests],
            [("2025-12-31", 1), ("2025-12-31", 2)],
        )
        self.assertTrue(all("fairBeginTimes" not in params for params in requests))
        self.assertEqual(result["resultList"], [match])

    def test_region_fallback_and_local_address_filter(self):
        param_error = server._error("UPSTREAM_PARAM_INVALID", "参数错误", upstream_code="21008")
        items = [
            {"nameId": "1", "enterpriseInfo": {"name": "A", "address": {"province": "福建省", "city": "厦门市"}}},
            {"nameId": "2", "enterpriseInfo": {"name": "B", "address": {"province": "江西省", "city": "南昌市"}}},
        ]
        with patch.object(server, "call_api", side_effect=[param_error, ok_result(items, total=2)]) as api:
            result = server.exhibition_bigdata_exhibitor_search(
                fairRegion="福建省,厦门市", pageIndex=1, pageSize=10, maxScanPages=1
            )
        self.assertEqual(api.call_count, 2)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["resultList"][0]["nameId"], "1")
        self.assertEqual(result["meta"]["regionFormatUsed"], "厦门市")
        self.assertEqual(result["meta"]["triedRegionFormats"], ["福建省,厦门市", "厦门市"])
        self.assertEqual(result["meta"]["regionFilter"], "local")

    def test_large_response_is_trimmed(self):
        items = [
            {
                "nameId": str(i),
                "enterpriseInfo": {"name": f"企业{i}"},
                "latestFair": [{"fairBeginTime": "2025-01-01", "fairExhibitsRange": "长" * 5000}],
            }
            for i in range(50)
        ]
        with patch.object(server, "call_api", return_value=ok_result(items, total=100001)):
            result = server.exhibition_bigdata_exhibitor_search(pageIndex=1, pageSize=50)
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), 48_000)
        self.assertIn("truncatedFields", result["meta"])
        self.assertLessEqual(len(result["resultList"][0]["latestFair"][0]["fairExhibitsRange"]), 161)

    def test_local_empty_page_is_explicit(self):
        items = [{"nameId": "1", "enterpriseInfo": {"name": "AA公司"}}]
        with patch.object(server, "call_api", return_value=ok_result(items, total=1)):
            result = server.exhibition_bigdata_exhibitor_search(
                matchKeyword="AA", pageIndex=2, pageSize=10, maxScanPages=1
            )
        self.assertEqual(result["code"], "EMPTY_PAGE")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["resultList"], [])


class StartupTests(unittest.TestCase):
    def test_each_transport_starts_once_without_stdout(self):
        for arguments, transport in (([], "stdio"), (["stdio"], "stdio"), (["sse"], "sse"), (["streamable-http"], "streamable-http")):
            with self.subTest(transport=transport, arguments=arguments):
                with patch.dict(os.environ, TEST_ENV), patch("dotenv.load_dotenv"), patch("sys.argv", [str(SERVER_PATH), *arguments]), patch("mcp.server.fastmcp.FastMCP.run") as run, patch("builtins.print") as output:
                    runpy.run_path(str(SERVER_PATH), run_name="__main__")
                run.assert_called_once_with(transport=transport)
                for call in output.call_args_list:
                    self.assertIs(call.kwargs.get("file"), __import__("sys").stderr)

    def test_unknown_transport_exits_without_running(self):
        with patch.dict(os.environ, TEST_ENV), patch("dotenv.load_dotenv"), patch("sys.argv", [str(SERVER_PATH), "invalid"]), patch("mcp.server.fastmcp.FastMCP.run") as run, patch("builtins.print"):
            with self.assertRaises(SystemExit) as result:
                runpy.run_path(str(SERVER_PATH), run_name="__main__")
        self.assertEqual(result.exception.code, 1)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
