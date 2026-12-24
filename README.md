# Inventory demand planner

Forecast demand for each product and see what to order, how much and why.

![The page for today in an invented shop: seven products need action, the most expensive problem first](docs/images/main.png)

## What it does

For small shops that reorder by feeling or in a spreadsheet. You upload products, suppliers and daily sales as CSV files,
and see what to order, how much and why.

- Forecasts weekly demand for each product, and says how the forecast did on recent weeks it had not seen.
- Corrects for days when the shelf was empty, so that a stockout does not look like low demand.
- Suggests one order for each supplier, with pack sizes, minimum quantities, minimum order value and an optional budget.
- Lists problems by urgency and by the money at stake: out of stock, will run out, demand jumped or dropped, too much
  stock, not selling, too new to forecast, unreliable forecast, sold below cost.
- Shows the calculation of every reorder point, and lets you correct the stock or adjust the forecast.
- Records orders as placed, received or cancelled. **Nothing is sent to a supplier.**
- Exports the plan as CSV, and can write a short buying note with Claude.

![One product: demand of a year, the forecast with its range, the test result and the calculation of the order](docs/images/product.png)

## How it works

```
CSV files ─► job: check every row ─► products, suppliers, sales
                                          │
           jobs: sales by week ─► correct empty shelves ─► test methods ─► forecast
                                          │
   reorder point = demand until the order after this one arrives + safety stock
                                          │
             problems, and one order for each supplier within budget and minimums
```

Six simple methods compete: two averages, a weighted average, a trend, one for occasional sales, and the same weeks of last
year. The choice is made on older weeks. A method other than the 8-week average must be at least 5% better. The latest 8
periods had no say in the choice, and measure the result.

Safety stock comes from the measured error of the forecast, the variation in delivery time and the service level, which is
95% unless you change it.

## Where AI is used, and how it is checked

Forecasts, problems and orders use no AI. They are plain calculations.

Claude only writes the buying note, and only when somebody asks. It receives up to 25 open problems and the order totals.
Code then removes each sentence that names an unknown product, or has a number that is not in the data of the products it
names. Removed sentences are shown with the reason. The check does not see numbers written as words, or wrong advice
without a number.

Without AI, everything else works, and the page says why there is no note.

## How good it is

All of this is synthetic data, made by a generator with known behaviour (steady, growing, seasonal, sudden jump, empty
shelves and others). Measured on 24 December 2026.

**Problems.** In 52 generated products, all 32 expected problems were found, with 1 false alarm:
`uv run pytest tests/unit/test_inventory_demand_planner.py -k known_behaviours`

**Forecasts.** For the 48 of them with enough history:

```sh
uv run python -c "
import json; from decimal import Decimal
from tests.unit.test_inventory_demand_planner import SPACE, SETTINGS, LAST, Supplier, daily, study
supplier = Supplier(SPACE, 'S', 14, 2, Decimal(0)); tests = []
for case in json.load(open('tests/inventory_cases.json'))['cases']:
    days = {d: (u, ok) for d, u, ok in daily(case['behaviour'], case['per_week'], case['seed'])}
    test = study(days, LAST, supplier, SETTINGS).backtest
    if test.folds: tests.append((case['per_week'], test))
error = sum(t.error / w for w, t in tests) / sum(t.baseline / w for w, t in tests)
print(len(tests), round(error, 3), round(sum(t.coverage for _, t in tests) / len(tests), 3))"
```

It prints `48 0.945 0.924`. The error was 5.5% smaller than that of a plain 4-week average. Stock at the reorder point was
enough in 92% of the test periods, where 95% was the goal. The gain comes mostly from seasonal and steady products. For
products that stopped selling or had empty shelves, the plain average was closer. After a sudden jump and in a strong
season, the stock was enough less often: about 7 to 8 of 10 periods.

In the invented shop that comes with the product, forecasts were 10.7% closer than the 4-week average (`GET /summary`).

This does not show how it does with real sales, which have promotions, holidays and mistakes. The page shows the test
result for each of your products. The buying note was tested with prepared answers only, not with a live model.

## Try it with the API

Create a key on the account page. The files of the invented shop are in `src/products/inventory_demand_planner/data`.

```sh
curl http://127.0.0.1:8000/api/v1/inventory-demand-planner/imports -H "Authorization: Bearer $KEY" \
  -F replace=true -F items=@items.csv -F suppliers=@suppliers.csv -F sales=@sales.csv
```

```json
{"importing": true, "import_error": null, "planning": false, "last_day": null, …}
```

Read `GET /shop` until `importing` and `planning` are false. Then ask for a plan within a budget:

```sh
curl "http://127.0.0.1:8000/api/v1/inventory-demand-planner/plan?budget=3000" -H "Authorization: Bearer $KEY"
```

```json
{"total": "2993.00", "orders": [{"supplier": "Okafor Ceramics", "lead_days": 28.0, "minimum": "400",
   "lines": [{"sku": "PLT-01", "name": "Dinner Plate", "units": 160.0, "cost": "1280.00", "stockout_risk": 1.0,
     "why": "0 in hand or on order, reorder at 104.5, fill up to 154.9"}, …]}], "deferred": […]}
```

## Limits

- UTF-8 CSV with commas and dates as YYYY-MM-DD, up to 5 MB together. Longer histories can be added in several files. The
  number of products depends on the plan: 500 in the free one. One error refuses the whole upload, and the old data stays.
- A day without a row counts as a day without sales. Send the sales of all products for the same days, otherwise some
  look as if they had stopped selling. Leave out a day that is not over yet.
- Sales do not reduce the stock. Count it, or send `on_hand` with the items file. The page warns when the last sales are
  more than 14 days old.
- Negative numbers are refused. Take returns out of the sales first.
- One supplier for each product, one place of storage and one currency, which is not named.
- An order can be received only in full.
- A single product cannot be deleted. Replace everything to remove products.
- Forecasts know nothing about holidays, promotions or prices. Use the adjustment for them, and set it back afterwards.
- With fewer than 60 weeks of history before the test, a yearly pattern is not tried. With only a few months, the forecast
  is an average and the page says that it was not tested.
- "Risk of running out" is the chance that the stock ends before the order after this one arrives, if nothing is ordered now.
- When two people save the planning rules at the same time, the last one wins. Products, suppliers and orders are protected
  against this.

## Data and privacy

- Stored: products, suppliers, daily sales of the last three years, forecasts, orders and notes, and the email address of
  the person who made a change, an order or a note. The uploaded files are deleted when they were read.
- The files need no data about your customers. Do not add any: unknown columns are ignored and not kept.
- Everybody in your organization sees and can change everything.
- Anthropic receives data only when somebody asks for a buying note: names, codes and figures of up to 25 open problems, and
  up to 50 suppliers with order totals, delivery days and remarks. The sales history is not sent.
- "Replace everything" deletes products, sales, orders and notes at once. Copies stay in the backups until those expire.
  There is no button that deletes without new data; deleting the organization's data completely is a task for the operator.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/inventory_demand_planner/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.
