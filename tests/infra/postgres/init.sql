-- Runs once when the Postgres volume is first created. These back the metadata store and
-- the memory event log; the seed source data lives in ClickHouse only.
CREATE DATABASE t2s_meta;
CREATE DATABASE t2s_memory;
