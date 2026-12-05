INSERT INTO __SCHEMA__.facts VALUES
 (101,'a','2026-10-25',10,'RUB','2026-10-25 03:00','new','S2','2026-10-25 04:00'),
 (102,'a','2026-10-26',20.000,'RUB','2026-10-26 03:00','old','S1',NULL),
 (103,'b','2026-10-25',30,'EUR','2026-10-25 01:00','old','S1',NULL),
 (105,'d','2026-10-25',50,'USD','2026-10-25 02:00','old','S1',NULL);
INSERT INTO __SCHEMA__.no_pk VALUES ('a',10),('a',11),('b',20), (NULL, 5);
INSERT INTO __SCHEMA__.auto_date VALUES ('a','2026-10-25 00:00','same'),('b','2026-10-26 00:00','new');
INSERT INTO __SCHEMA__.zoned VALUES ('before','2026-10-24 20:59:59+00','new'),
 ('start','2026-10-24 21:00:00+00','same'), ('last','2026-10-25 20:59:59+00','same'),
 ('end','2026-10-25 21:00:00+00','new');
INSERT INTO __SCHEMA__.nullable_key VALUES (NULL,'same'),('a','new');
INSERT INTO __SCHEMA__.typed VALUES ('a',100.00,0.000000123456789,E'a\x1fb','{"a":1,"b":2}',ARRAY[1,2],decode('00ff','hex'),'2026-10-24 22:00+00'),
 ('b',10,1.0000002,'','{"a":1}',ARRAY[2,1],decode('00fe','hex'),'2026-10-25 00:00+00');
ALTER TABLE __SCHEMA__.schema_change ALTER COLUMN v TYPE numeric(12,3);
ALTER TABLE __SCHEMA__.schema_change DROP COLUMN audit;
INSERT INTO __SCHEMA__.schema_change VALUES ('a', 1.20);
ALTER TABLE __SCHEMA__.pk_change ADD PRIMARY KEY (v);
INSERT INTO __SCHEMA__.pk_change VALUES ('a','x');
INSERT INTO __SCHEMA__.quoted VALUES ('a','new',10.0);
