CREATE TABLE __SCHEMA__.facts (
    rid integer PRIMARY KEY, nk text NOT NULL, delivery_date date NOT NULL,
    amount numeric, currency text, created_at timestamp, audit text,
    source_id text, deleted_at timestamp
);
CREATE TABLE __SCHEMA__.clean (nk text PRIMARY KEY, amount numeric);
INSERT INTO __SCHEMA__.clean VALUES ('a', 100.00), ('b', NULL);
CREATE TABLE __SCHEMA__.composite (nk text, rid integer, v text, PRIMARY KEY (nk,rid));
INSERT INTO __SCHEMA__.composite VALUES ('a', 1, 'a'), ('a', 2, 'b');
CREATE TABLE __SCHEMA__.no_pk (nk text, amount numeric);
CREATE TABLE __SCHEMA__.keys_only (nk text PRIMARY KEY);
INSERT INTO __SCHEMA__.keys_only VALUES ('a'), ('b');
CREATE TABLE __SCHEMA__.ignored_only (rid integer PRIMARY KEY);
INSERT INTO __SCHEMA__.ignored_only VALUES (1);
CREATE TABLE __SCHEMA__.auto_date (nk text PRIMARY KEY, created_at timestamp, v text);
CREATE TABLE __SCHEMA__.ambiguous_date (nk text PRIMARY KEY, created_at timestamp, updated_at timestamp);
CREATE TABLE __SCHEMA__.invalid_date (nk text PRIMARY KEY, created_at text);
INSERT INTO __SCHEMA__.invalid_date VALUES ('a','2026-10-25');
CREATE TABLE __SCHEMA__.zoned (nk text PRIMARY KEY, event_at timestamptz, v text);
CREATE TABLE __SCHEMA__.nullable_key (nk text, v text);
CREATE TABLE __SCHEMA__.typed (nk text PRIMARY KEY, n numeric, f double precision,
    txt text, j jsonb, a integer[], b bytea, ts timestamptz);
CREATE TABLE __SCHEMA__.schema_change (nk text PRIMARY KEY, v numeric(10,2), audit text);
CREATE TABLE __SCHEMA__.pk_change (nk text NOT NULL, v text NOT NULL);
CREATE TABLE __SCHEMA__.quoted ("BusinessKey" text PRIMARY KEY, "Audit" text, "Amount" numeric);
CREATE TABLE __SCHEMA__.unsupported (nk text PRIMARY KEY, shape point);
INSERT INTO __SCHEMA__.unsupported VALUES ('a', point(1,2));
CREATE TABLE __SCHEMA__.empty (nk text PRIMARY KEY, v text);
-- User-defined types must compare independently of database-local OIDs.
CREATE TYPE __SCHEMA__.ent_types AS ENUM ('sum', 'avg', 'NULL');
CREATE DOMAIN __SCHEMA__.amount_domain AS numeric CHECK (VALUE >= 0);
CREATE DOMAIN __SCHEMA__.nested_amount AS __SCHEMA__.amount_domain;
CREATE DOMAIN __SCHEMA__.enum_domain AS __SCHEMA__.ent_types;
CREATE TABLE __SCHEMA__.custom_types (
    nk text PRIMARY KEY, aggregation_type __SCHEMA__.ent_types,
    amount __SCHEMA__.nested_amount, choice __SCHEMA__.enum_domain,
    choices __SCHEMA__.ent_types[], amounts __SCHEMA__.amount_domain[]
);
CREATE TABLE __SCHEMA__.enum_key (aggregation_type __SCHEMA__.ent_types PRIMARY KEY, v text);
INSERT INTO __SCHEMA__.enum_key VALUES ('sum','same'), ('NULL','literal');
CREATE TYPE __SCHEMA__.different_enum AS ENUM ('first', 'last');
CREATE TABLE __SCHEMA__.enum_definition (nk integer PRIMARY KEY, v __SCHEMA__.different_enum);
INSERT INTO __SCHEMA__.enum_definition VALUES (1,'first');
CREATE DOMAIN __SCHEMA__.different_domain AS numeric CONSTRAINT domain_check CHECK (VALUE >= 0);
CREATE TABLE __SCHEMA__.domain_definition (nk integer PRIMARY KEY, v __SCHEMA__.different_domain);
INSERT INTO __SCHEMA__.domain_definition VALUES (1,10);
CREATE DOMAIN __SCHEMA__.unsupported_domain AS point;
CREATE TABLE __SCHEMA__.domain_unsupported (nk integer PRIMARY KEY, v __SCHEMA__.unsupported_domain);
INSERT INTO __SCHEMA__.domain_unsupported VALUES (1,point(1,2));
CREATE TABLE __SCHEMA__.mixed_types (nk integer PRIMARY KEY, amount numeric, shape point);
INSERT INTO __SCHEMA__.mixed_types VALUES (1,10,point(1,2)), (2,20,point(3,4));
CREATE TABLE __SCHEMA__.only_unsupported (shape point);
INSERT INTO __SCHEMA__.only_unsupported VALUES (point(1,2));
