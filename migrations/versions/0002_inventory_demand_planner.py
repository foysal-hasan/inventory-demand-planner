"""Inventory demand planner: suppliers, items with their plans, sales, orders and buying notes."""

from alembic import op

revision = "inventory_demand_planner_01"
down_revision = "0001"

TABLES = (
    "inventory_shops", "inventory_suppliers", "inventory_items", "inventory_sales", "inventory_problems",
    "inventory_orders", "inventory_notes",
)


def upgrade() -> None:
    op.execute("""
    CREATE TABLE inventory_shops (
        org_id uuid PRIMARY KEY REFERENCES organizations ON DELETE CASCADE,
        run int NOT NULL DEFAULT 0,
        upload jsonb,
        import_error text,
        revision int NOT NULL DEFAULT 0,
        planning boolean NOT NULL DEFAULT false,
        plan_error text,
        last_day date,
        service_level float8 NOT NULL DEFAULT 0.95,
        review_days float8 NOT NULL DEFAULT 7,
        cover_days float8 NOT NULL DEFAULT 21,
        max_cover_days float8 NOT NULL DEFAULT 90,
        updated_by text,
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE inventory_suppliers (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        name text NOT NULL,
        lead_days float8 NOT NULL,
        lead_days_sd float8 NOT NULL,
        min_order_value numeric NOT NULL,
        revision int NOT NULL DEFAULT 1,
        updated_by text,
        UNIQUE (org_id, name),
        UNIQUE (org_id, id)
    );
    CREATE TABLE inventory_items (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        supplier_id uuid NOT NULL,
        sku text NOT NULL,
        name text NOT NULL,
        unit_cost numeric NOT NULL,
        price numeric NOT NULL,
        on_hand numeric NOT NULL,
        on_order numeric NOT NULL,
        pack_size numeric NOT NULL,
        min_order_qty numeric NOT NULL,
        adjust_pct float8 NOT NULL DEFAULT 0,
        revision int NOT NULL DEFAULT 1,
        planned boolean NOT NULL DEFAULT false,
        forecast jsonb,
        plan jsonb,
        updated_by text,
        UNIQUE (org_id, sku),
        UNIQUE (org_id, id),
        FOREIGN KEY (org_id, supplier_id) REFERENCES inventory_suppliers (org_id, id) ON DELETE CASCADE
    );
    CREATE INDEX ON inventory_items (org_id, supplier_id);
    CREATE INDEX ON inventory_items (org_id, id) WHERE NOT planned;
    CREATE TABLE inventory_sales (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        item_id uuid NOT NULL,
        day date NOT NULL,
        units float8 NOT NULL,
        in_stock boolean NOT NULL,
        PRIMARY KEY (org_id, item_id, day),
        FOREIGN KEY (org_id, item_id) REFERENCES inventory_items (org_id, id) ON DELETE CASCADE
    );
    CREATE TABLE inventory_problems (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        item_id uuid NOT NULL,
        code text NOT NULL,
        level text NOT NULL CHECK (level IN ('urgent', 'decide', 'watch')),
        why text NOT NULL,
        action text NOT NULL,
        money numeric NOT NULL,
        rank smallint NOT NULL GENERATED ALWAYS AS
            (CASE level WHEN 'urgent' THEN 0 WHEN 'decide' THEN 1 ELSE 2 END) STORED,
        FOREIGN KEY (org_id, item_id) REFERENCES inventory_items (org_id, id) ON DELETE CASCADE
    );
    CREATE INDEX ON inventory_problems (org_id, rank, (-money), id);
    CREATE INDEX ON inventory_problems (org_id, item_id);
    CREATE TABLE inventory_orders (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        supplier_id uuid NOT NULL,
        supplier text NOT NULL,
        status text NOT NULL DEFAULT 'placed' CHECK (status IN ('placed', 'received', 'cancelled')),
        total numeric NOT NULL,
        lines jsonb NOT NULL,
        placed_by text NOT NULL,
        placed_at timestamptz NOT NULL DEFAULT now(),
        closed_by text,
        closed_at timestamptz,
        FOREIGN KEY (org_id, supplier_id) REFERENCES inventory_suppliers (org_id, id) ON DELETE CASCADE
    );
    CREATE INDEX ON inventory_orders (org_id, id DESC);
    CREATE INDEX ON inventory_orders (org_id, supplier_id);
    CREATE TABLE inventory_notes (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        sentences jsonb NOT NULL DEFAULT '[]',
        removed jsonb NOT NULL DEFAULT '[]',
        error text,
        requested_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON inventory_notes (org_id, id DESC);
    CREATE UNIQUE INDEX ON inventory_notes (org_id) WHERE status = 'working';
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON {table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(reversed(TABLES))}")
