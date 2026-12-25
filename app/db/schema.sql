create table if not exists hubs(
    hub_id serial primary key,
    hub_code varchar(20) unique not null,
    hub_name varchar(100) not null,
    region varchar(50) not null
);
-- Разные id для разных систем могут ссылаться на один и тот же hub_id, поэтому уникальный ключ составной
create table if not exists hubs_external_ids(
    hub_id int not null references hubs(hub_id) on delete cascade,
    system_name varchar(50) not null,
    external_id int not null,
    primary key (hub_id, system_name, external_id),
    unique (system_name, external_id)
);

--Категории товаров с вложенностью 
create table if not exists categories(
    category_id serial primary key,
    category_name varchar(100) not null,
    parent_category_id int references categories(category_id) on delete set null 
);
-- Метрики для каждого хаба по дням и категориям товаров
create table if not exists metrics_daily(
    hub_id int not null references hubs(hub_id) on delete cascade,
    metric_date date not null,
    category_id int not null references categories(category_id) on delete restrict, -- нельзя удалить категорию, если есть метрики по ней
    order_count int not null check (order_count >= 0),
    order_sum numeric(12, 2) not null check (order_sum >= 0),
    items_shipped int not null check (items_shipped >= 0),
    primary key (hub_id, metric_date, category_id)
);

create index if not exists idx_metrics_daily_hub_date on metrics_daily(metric_date, hub_id);

create table if not exists hub_targets(
    hub_id int not null references hubs(hub_id) on delete cascade,
    target_date date not null,
    category_id int not null references categories(category_id) on delete restrict, -- нельзя удалить категорию, если есть метрики по ней
    order_count_target int not null check (order_count_target >= 0),
    order_sum_target numeric(12, 2) not null check (order_sum_target >= 0),
    items_shipped_target int not null check (items_shipped_target >= 0),
    primary key (hub_id, target_date, category_id)
);