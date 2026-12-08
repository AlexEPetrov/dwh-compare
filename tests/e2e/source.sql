INSERT INTO __SCHEMA__.facts VALUES
 (1,'a','2026-10-25',100,'RUB','2026-10-25 00:00','old','S1',NULL),
 (2,'a','2026-10-26',20,'RUB','2026-10-26 00:00','old','S1',NULL),
 (3,'b','2026-10-25',30,'USD','2026-10-25 01:00','old','S1',NULL),
 (4,'c','2026-10-25',40,'USD','2026-10-25 02:00','old','S1',NULL);
INSERT INTO __SCHEMA__.no_pk VALUES ('a',10),('a',10.00),('b',20), (NULL, 5);
INSERT INTO __SCHEMA__.auto_date VALUES ('a','2026-10-25 00:00','same'),('b','2026-10-26 00:00','old');
INSERT INTO __SCHEMA__.zoned VALUES ('before','2026-10-24 20:59:59+00','old'),
 ('start','2026-10-24 21:00:00+00','same'), ('last','2026-10-25 20:59:59+00','same'),
 ('end','2026-10-25 21:00:00+00','old');
INSERT INTO __SCHEMA__.nullable_key VALUES (NULL,'same'),('a','old');
INSERT INTO __SCHEMA__.typed VALUES ('a',100,0.000000123456789,E'a\x1fb','{"b":2,"a":1}',ARRAY[1,2],decode('00ff','hex'),'2026-10-25 01:00+03'),
 ('b',100,1.0000001,NULL,'{"a":1}',ARRAY[1,2],decode('00ff','hex'),'2026-10-25 00:00+00');
INSERT INTO __SCHEMA__.schema_change VALUES ('a', 1.20, 'old');
ALTER TABLE __SCHEMA__.pk_change ADD PRIMARY KEY (nk);
INSERT INTO __SCHEMA__.pk_change VALUES ('a','x');
INSERT INTO __SCHEMA__.quoted VALUES ('a','old',10);
INSERT INTO __SCHEMA__.custom_types VALUES
 ('a','sum',100.00,'sum','{sum,NULL,"NULL"}','{10.00,20}'),
 ('b','sum',10.00,'avg','{sum,avg}','{10,20}'),
 ('c',NULL,NULL,NULL,NULL,NULL);

CREATE MATERIALIZED VIEW __SCHEMA__.mv_clean AS SELECT * FROM __SCHEMA__.clean;
CREATE MATERIALIZED VIEW __SCHEMA__.mv_custom_types AS SELECT * FROM __SCHEMA__.custom_types;
