-- Initialize multiple isolated tenant databases for local production-like staging.
-- Each database is a separate tenant data store referenced by tenant binding targets.
-- These run against the default POSTGRES_DB via the docker entrypoint.

CREATE DATABASE org1_analytics;
CREATE DATABASE org2_warehouse;
CREATE DATABASE org3_catalog;

\connect org1_analytics
CREATE TABLE IF NOT EXISTS customers (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    name TEXT NOT NULL
);
INSERT INTO customers (email, name) VALUES ('alice@org1.example.test', 'Alice Org1') ON CONFLICT DO NOTHING;
INSERT INTO customers (email, name) VALUES ('bob@org1.example.test', 'Bob Org1') ON CONFLICT DO NOTHING;

\connect org2_warehouse
CREATE TABLE IF NOT EXISTS customers (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    name TEXT NOT NULL
);
INSERT INTO customers (email, name) VALUES ('carol@org2.example.test', 'Carol Org2') ON CONFLICT DO NOTHING;

\connect org3_catalog
CREATE TABLE IF NOT EXISTS products (
    id SERIAL PRIMARY KEY,
    sku TEXT NOT NULL,
    price_cents INTEGER NOT NULL
);
INSERT INTO products (sku, price_cents) VALUES ('SKU-001', 999) ON CONFLICT DO NOTHING;

\connect ${POSTGRES_DB:-orqestra}
