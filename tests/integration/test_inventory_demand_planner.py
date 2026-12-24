import asyncio
from typing import Any

import httpx
import pytest

from foundation.domain.errors import Unavailable
from foundation.infrastructure.jobs import MAX_ATTEMPTS
from products.inventory_demand_planner.application import planning
from tests.conftest import World

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/inventory-demand-planner"
SUPPLIERS = "supplier,lead_days,min_order_value\nS,14,0\n"
ITEMS = "sku,name,supplier,unit_cost,price,on_hand\nA,=HYPERLINK(1),S,5,12,3\n"
SALES = "date,sku,units\n" + "".join(f"2026-{m:02}-{d:02},A,2\n" for m in (8, 9, 10, 11) for d in range(1, 31))
TABLES = ("shops", "suppliers", "items", "sales", "problems", "orders", "notes")


async def send(client: httpx.AsyncClient, replace: bool = False, **files: str) -> httpx.Response:
    given = {name: (f"{name}.csv", text.encode(), "text/csv") for name, text in files.items()}
    return await client.post(f"{BASE}/imports", files=given, data={"replace": str(replace).lower()})


async def small_shop(world: World, email: str = "sam@example.com") -> httpx.AsyncClient:
    client = await world.sign_up(email, email)
    assert (await send(client, True, items=ITEMS, suppliers=SUPPLIERS, sales=SALES)).status_code == 202
    await world.work()
    return client


async def sample_shop(world: World, email: str = "sam@example.com") -> httpx.AsyncClient:
    client = await world.sign_up(email, email)
    assert (await client.post(f"{BASE}/imports/sample")).status_code == 202
    await world.work()
    return client


async def read(client: httpx.AsyncClient, path: str, **params: Any) -> Any:
    response = await client.get(f"{BASE}/{path}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def first_item(client: httpx.AsyncClient) -> dict[str, Any]:
    return await read(client, f"items/{(await read(client, 'items'))[0]['id']}")


async def order_body(client: httpx.AsyncClient) -> dict[str, Any]:
    [order] = (await read(client, "plan"))["orders"]
    lines = [{"sku": x["sku"], "units": x["units"]} for x in order["lines"]]
    return {"supplier_id": order["supplier_id"], "revision": order["revision"], "lines": lines}


async def test_sample_shop(world: World) -> None:
    client = await sample_shop(world)
    shop = await read(client, "shop")
    assert (shop["importing"], shop["planning"], shop["last_day"]) == (False, False, "2026-12-20")
    summary = await read(client, "summary")
    assert (summary["products"], summary["to_order"], summary["urgent"]) == (18, 11, 7)
    assert (summary["stock_value"], summary["order_value"], summary["slow_cash"]) == ("8839.40", "10601.00", "2615.41")
    assert summary["error_vs_average"] == -0.107
    problems = await read(client, "problems", limit=100)
    expected = {
        ("PLT-01", "out_of_stock"), ("VAS-01", "demand_jump"), ("DIF-01", "dead_stock"), ("SOA-02", "hidden_demand"),
        ("BWL-01", "overstock"), ("RUN-01", "short_history"),
    }
    assert expected <= {(p["sku"], p["code"]) for p in problems}
    page = await read(client, "problems", limit=4)
    rest = await read(client, "problems", limit=100, after=page[-1]["id"])
    assert page + rest == problems and problems[0]["level"] == "urgent"
    plan = await read(client, "plan", budget=3000)
    assert plan["total"] == "2993.00" and plan["deferred"][0]["name"] == "Espresso Cup Pair"
    [candle] = await read(client, "items", search="spice")
    assert candle["plan"]["reorder_at"] == 146.4 and candle["plan"]["order_units"] == 192
    detail = await read(client, f"items/{candle['id']}")
    assert detail["forecast"]["model_name"].startswith("same weeks last year")
    assert len(detail["forecast"]["weeks"]) == 130


async def test_order_life_cycle(world: World) -> None:
    client = await small_shop(world)
    body = await order_body(client)
    units = body["lines"][0]["units"]
    placed = await client.post(f"{BASE}/orders", json=body)
    assert placed.status_code == 201 and placed.json()["placed_by"] == "sam@example.com"
    assert (await read(client, "plan"))["planning"] is True
    await world.work()
    assert (await first_item(client))["on_order"] == units and (await read(client, "plan"))["orders"] == []
    url = f"{BASE}/orders/{placed.json()['id']}"
    answers = await asyncio.gather(*(client.post(f"{url}/receive") for _ in range(4)))
    assert sorted(r.status_code for r in answers) == [200, 409, 409, 409]
    await world.work()
    item = await first_item(client)
    assert item["on_order"] == 0 and item["on_hand"] == 3 + units
    assert (await client.post(f"{url}/cancel")).status_code == 409
    [order] = await read(client, "orders")
    assert order["status"] == "received" and order["closed_by"] == "sam@example.com"


async def test_two_people_cannot_place_the_same_order(world: World) -> None:
    client = await small_shop(world)
    body = await order_body(client)
    answers = await asyncio.gather(*(client.post(f"{BASE}/orders", json=body) for _ in range(4)))
    assert sorted(r.status_code for r in answers) == [201, 409, 409, 409]
    assert (await first_item(client))["on_order"] == body["lines"][0]["units"]
    [order] = await read(client, "orders")
    assert (await client.post(f"{BASE}/orders/{order['id']}/cancel")).json()["status"] == "cancelled"
    item = await first_item(client)
    assert item["on_order"] == 0 and item["on_hand"] == 3


async def test_wrong_orders_are_refused(world: World) -> None:
    client = await small_shop(world)
    body = await order_body(client)
    for lines in ([{"sku": "Z", "units": 5}], [{"sku": "A", "units": 0}], []):
        assert (await client.post(f"{BASE}/orders", json=body | {"lines": lines})).status_code == 422
    unknown = body | {"supplier_id": body["supplier_id"][:-4] + "0000"}
    assert (await client.post(f"{BASE}/orders", json=unknown)).status_code == 404


async def test_corrections_change_the_plan(world: World) -> None:
    client = await small_shop(world)
    before = await first_item(client)
    url = f"{BASE}/items/{before['id']}"
    body = {"revision": before["revision"], "on_hand": 1000, "adjust_pct": 50}
    assert (await client.patch(url, json=body)).status_code == 200
    assert (await client.patch(url, json=body)).status_code == 409
    await world.work()
    after = await first_item(client)
    assert after["plan"]["order_units"] == 0
    assert after["plan"]["weekly_demand"] == pytest.approx(before["plan"]["weekly_demand"] * 1.5, abs=0.02)
    assert (await client.patch(url, json={"revision": after["revision"], "on_hand": -1})).status_code == 422
    [supplier] = await read(client, "suppliers")
    slower = {"revision": supplier["revision"], "lead_days": 40, "lead_days_sd": 0, "min_order_value": 0}
    supplier_url = f"{BASE}/suppliers/{supplier['id']}"
    assert (await client.put(supplier_url, json=slower)).json()["revision"] == supplier["revision"] + 1
    assert (await client.put(supplier_url, json=slower)).status_code == 409
    await world.work()
    slow = await first_item(client)
    assert slow["plan"]["reorder_at"] > after["plan"]["reorder_at"]
    settings = await read(client, "settings")
    assert (await client.put(f"{BASE}/settings", json=settings | {"service_level": 2})).status_code == 422
    assert (await client.put(f"{BASE}/settings", json=settings | {"service_level": 0.8})).status_code == 200
    await world.work()
    assert (await first_item(client))["plan"]["safety_stock"] < slow["plan"]["safety_stock"]


async def test_new_rows_are_added_and_known_rows_corrected(world: World) -> None:
    client = await small_shop(world)
    item = await first_item(client)
    await client.patch(f"{BASE}/items/{item['id']}", json={"revision": item["revision"], "adjust_pct": 10})
    items = "sku,name,supplier,unit_cost,price,on_hand\nA,Mug,S,5,12,9\nB,Bowl,T,5,12,3\n"
    sales = "date,sku,units\n2026-11-30,A,30\n2026-11-30,B,4\n"
    assert (await send(client, items=items, suppliers="supplier,lead_days\nT,3\n", sales=sales)).status_code == 202
    assert (await send(client, sales=sales)).status_code == 409
    await world.work()
    mug, bowl = await read(client, "items")
    assert (mug["name"], mug["on_hand"], mug["adjust_pct"], bowl["supplier"]) == ("Mug", 9, 10, "T")
    assert (await first_item(client))["forecast"]["sold"][-1] == 6 * 2 + 30
    page = await read(client, "items", limit=1)
    assert [i["sku"] for i in page + await read(client, "items", after=page[0]["id"])] == ["A", "B"]


async def test_columns_that_a_file_leaves_out_keep_their_values(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    items = "sku,name,supplier,unit_cost,price,on_hand,pack_size,min_order_qty\nA,Mug,S,5,12,3,6,12\n"
    suppliers = "supplier,lead_days,lead_days_sd,min_order_value\nS,14,2,50\n"
    await send(client, True, items=items, suppliers=suppliers, sales=SALES)
    await world.work()
    assert (await client.post(f"{BASE}/orders", json=await order_body(client))).status_code == 201
    ordered = (await first_item(client))["on_order"]
    assert ordered > 0
    await send(client, items=ITEMS, suppliers="supplier,lead_days\nS,10\n")
    await world.work()
    item, [supplier] = await first_item(client), await read(client, "suppliers")
    assert (item["on_order"], item["pack_size"], item["min_order_qty"]) == (ordered, 6, 12)
    assert (supplier["lead_days"], supplier["lead_days_sd"], supplier["min_order_value"]) == (10, 2, "50")


async def test_a_bad_file_keeps_the_old_shop(world: World) -> None:
    client = await small_shop(world)
    assert (await send(client)).status_code == 422
    assert (await send(client, True, sales=SALES)).status_code == 422
    assert (await send(client, sales="\x00")).status_code == 422
    for files in (
        {"items": ITEMS, "suppliers": SUPPLIERS, "sales": "date,sku,units\nx,A,1\n"},
        {"items": ITEMS + "".join(f"X{i},x,S,1,2,3\n" for i in range(500)), "suppliers": SUPPLIERS, "sales": SALES},
    ):
        await send(client, True, **files)
        await world.work()
        shop = await read(client, "shop")
        assert ("YYYY-MM-DD" in shop["import_error"]) or ("500 products" in shop["import_error"])
        assert (await read(client, "summary"))["products"] == 1 and not shop["importing"]


async def test_products_without_sales_do_not_keep_the_worker_busy(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await send(client, items=ITEMS, suppliers=SUPPLIERS)
    await world.work()
    assert (await read(client, "shop"))["planning"] is False
    assert (await client.get(f"{BASE}/summary")).status_code == 409
    assert (await read(client, "items"))[0]["plan"] is None
    await send(client, sales=SALES)
    await world.work()
    assert (await read(client, "items"))[0]["plan"]["order_units"] > 0


async def test_a_change_during_a_calculation_is_not_overwritten(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await small_shop(world)
    item = await first_item(client)
    url = f"{BASE}/items/{item['id']}"
    first = await client.patch(url, json={"revision": item["revision"], "on_hand": 10})
    loop, calculate = asyncio.get_running_loop(), planning.calculate

    def interrupted(*args: Any) -> Any:
        monkeypatch.setattr(planning, "calculate", calculate)
        body = {"revision": first.json()["revision"], "on_hand": 5000}
        asyncio.run_coroutine_threadsafe(client.patch(url, json=body), loop).result()
        return calculate(*args)

    monkeypatch.setattr(planning, "calculate", interrupted)
    assert await world.worker.run_one()
    assert (await read(client, "shop"))["planning"] is True
    await world.work()
    after = await first_item(client)
    assert after["on_hand"] == after["plan"]["position"] == 5000 and (await read(client, "shop"))["planning"] is False


async def test_a_failing_calculation_can_be_continued(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await small_shop(world)
    settings = await read(client, "settings")
    with monkeypatch.context() as patch:
        patch.setattr(planning, "calculate", lambda *_: 1 / 0)
        await client.put(f"{BASE}/settings", json=settings)
        for _ in range(MAX_ATTEMPTS):
            assert await world.worker.run_one()
            async with world.services.database.transaction() as db:
                await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL")
    shop = await read(client, "shop")
    assert "app failed" in shop["plan_error"] and not shop["planning"]
    assert (await client.post(f"{BASE}/plan")).status_code == 202
    await world.work()
    assert (await read(client, "shop"))["plan_error"] is None
    assert (await client.post(f"{BASE}/plan")).status_code == 409


async def test_csv_export_and_budget(world: World) -> None:
    client = await small_shop(world)
    export = await client.get(f"{BASE}/plan.csv")
    assert "S,A,'=HYPERLINK(1)," in export.text and "attachment" in export.headers["content-disposition"]
    assert float((await read(client, "plan", budget=50))["total"]) <= 50
    for bad in ("-1", "x", "NaN", "Infinity"):
        assert (await client.get(f"{BASE}/plan", params={"budget": bad})).status_code == 422


async def test_a_note_keeps_only_checked_sentences(world: World) -> None:
    client = await small_shop(world)
    world.model.answers = [{"sentences": [
        {"text": "Order A now: 3 units are left.", "skus": ["A"]}, {"text": "You will save 2,000.", "skus": ["A"]},
    ]}]
    note = await client.post(f"{BASE}/notes")
    assert note.status_code == 202 and (await client.post(f"{BASE}/notes")).status_code == 409
    await world.work()
    done = await read(client, f"notes/{note.json()['id']}")
    assert [s["text"] for s in done["sentences"]] == ["Order A now: 3 units are left."]
    assert "2000" in done["removed"][0]["why"] and "=HYPERLINK(1)" in world.model.prompts[0]


async def test_without_ai_the_plan_works_and_the_reason_is_shown(world: World) -> None:
    client = await small_shop(world)
    await client.post(f"{BASE}/notes")
    await world.work()
    world.model.answers = [Unavailable("The AI service is busy.")]
    await client.post(f"{BASE}/notes")
    await world.work()
    busy, off = await read(client, "notes")
    assert busy["error"] == "The AI service is busy." and "not switched on" in off["error"]
    assert off["sentences"] == [] and (await read(client, "plan"))["orders"]


async def test_customers_cannot_reach_each_other(world: World) -> None:
    ann, bob = await small_shop(world, "ann@example.com"), await world.sign_up("bob@example.com", "Bob")
    body, item = await order_body(ann), await first_item(ann)
    order = (await ann.post(f"{BASE}/orders", json=body)).json()["id"]
    await world.work()
    note = (await ann.post(f"{BASE}/notes")).json()["id"]
    supplier = {"revision": 2, "lead_days": 1, "lead_days_sd": 0, "min_order_value": 0}
    attempts = [
        bob.get(f"{BASE}/items/{item['id']}"), bob.patch(f"{BASE}/items/{item['id']}", json={"revision": 1}),
        bob.put(f"{BASE}/suppliers/{body['supplier_id']}", json=supplier), bob.post(f"{BASE}/orders", json=body),
        bob.post(f"{BASE}/orders/{order}/receive"), bob.post(f"{BASE}/orders/{order}/cancel"),
        bob.get(f"{BASE}/notes/{note}"),
    ]
    assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    for path in ("items", "problems", "suppliers", "orders", "notes"):
        assert await read(bob, path) == []
    assert (await read(ann, "orders"))[0]["status"] == "placed"


async def test_the_database_itself_separates_customers(world: World) -> None:
    client = await small_shop(world)
    await client.post(f"{BASE}/orders", json=await order_body(client))
    await world.work()
    await client.post(f"{BASE}/notes")
    item = await first_item(client)
    await client.patch(f"{BASE}/items/{item['id']}", json={"revision": item["revision"], "on_hand": 9000})
    await world.work()
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]

    async def rows(org_id: Any, table: str) -> int:
        async with world.services.database.transaction(org_id) as db:
            return (await (await db.execute(f"SELECT count(*) AS n FROM inventory_{table}")).fetchone())["n"]

    assert all([await rows(org, table) > 0 for table in TABLES])
    assert [await rows(None, table) for table in TABLES] == [0] * len(TABLES)
