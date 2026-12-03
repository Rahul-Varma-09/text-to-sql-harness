-- What SourceObject carries beyond its columns: the storage engine (compilers read it, e.g. a
-- ReplacingMergeTree needs FINAL) and the foreign keys the source declares.
ALTER TABLE catalog_objects
    ADD COLUMN engine text NOT NULL DEFAULT '',
    ADD COLUMN foreign_keys jsonb NOT NULL DEFAULT '[]'::jsonb;
