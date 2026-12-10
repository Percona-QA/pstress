-- Random statements for the vector_hnsw feature. Blanks are explained in
-- ext/pstress_ext/template.py.
--
-- w=N is how often a line runs relative to the others. The weights below add
-- up to about 300, and 4 threads run about 1,000 statements per second, so
-- w=1 is roughly 3 runs per second and w=0.02 roughly 4 per minute.
-- summary.txt lists how often each line really ran, and how often it succeeded.
-- [groups] after w=: the options in feature.yaml multiply the line's weight
-- (rows, dup, ddl, search, odd).

-- rows: inserts outweigh deletes so the tables grow; the range delete below
-- keeps them from growing without end. Vector shapes as the C++ engine makes
-- them: uniform, Gaussian, clustered around 4 centres, duplicates, zero.
w=40   [rows] INSERT INTO {table} (v, n) VALUES ({vector}, {int:1-100})
w=8    [rows] INSERT INTO {table} (v, n) VALUES ({vector:normal}, {int:1-100})
w=8    [rows] INSERT INTO {table} (v, n) VALUES ({vector:cluster}, {int:1-100})
w=4    [rows,dup] INSERT INTO {table} (v, n) VALUES ({vector:dup}, {int:1-100})
w=5    [rows] INSERT INTO {table} (v, n) VALUES ({vector}, {int:1-100}), ({vector:cluster}, {int:1-100}), ({vector:normal}, {int:1-100}), ({vector:dup}, {int:1-100}), ({vector}, {int:1-100})
w=1    [rows] INSERT INTO {table} (v, n) VALUES ({vector:zero}, 0)
w=2    [rows] INSERT INTO {table} (v, n) SELECT v, n FROM {table} WHERE id > {id} ORDER BY id LIMIT {int:1-10}
w=2    [rows] INSERT INTO {table} (id, v, n) VALUES ({id}, {vector}, {int:1-100}) ON DUPLICATE KEY UPDATE v = VALUES(v), n = n + 1
w=20   [rows] UPDATE {table} SET v = {vector} WHERE id = {id}
w=3    [rows] UPDATE {table} SET v = {vector:row} WHERE id = {id}
w=5    [rows] UPDATE {table} SET n = {int:1-100} WHERE id = {id}
w=5    [rows] REPLACE INTO {table} (id, v, n) VALUES ({id}, {vector:cluster}, {int:1-100})
w=20   [rows] DELETE FROM {table} WHERE id = {id}
w=0.3  [rows] DELETE FROM {table} WHERE id < {id} ORDER BY id LIMIT 300

-- index DDL: one vector index per table is supported, so an ADD while the
-- index exists fails (1235) and costs little; a real build happens after a
-- DROP, a replace, FORCE or OPTIMIZE. A build is long DDL: pstress's own
-- LOCK INSTANCE FOR BACKUP waits for it and pstress's DDL and DML queue
-- behind that, so builds are kept small (M <= 24, ef_construction <= 128,
-- the default 200 is never used) and rare (the four rebuild lines).
-- The checks judge only indexes with M >= 16 (a lower-M graph is not fully
-- connected, see checks.py), so about 3 in 4 new indexes get M 16-24.
w=0.3  [ddl] ALTER TABLE {table} ADD VECTOR KEY vk ({column:vector}) TYPE hnsw (M = {int:16-24}, ef_construction = {int:8-128}, metric = {choice:euclidean|cosine})
w=0.1  [ddl] ALTER TABLE {table} ADD VECTOR KEY vk ({column:vector}) TYPE hnsw (M = {int:2-15}, ef_construction = {int:8-128}, metric = {choice:euclidean|cosine})
w=0.1  [ddl] CREATE VECTOR INDEX vk ON {table} ({column:vector}) TYPE hnsw (M = {int:16-24}, ef_construction = {int:8-128}, metric = {choice:euclidean|cosine})
w=0.04 [ddl] ALTER TABLE {table} DROP INDEX {index:vector}
w=0.03 [ddl] ALTER TABLE {table} DROP INDEX {index:vector}, ADD VECTOR KEY vk ({column:vector}) TYPE hnsw (M = {int:2-24}, ef_construction = {int:8-128}, metric = {choice:euclidean|cosine}), ALGORITHM={choice:INPLACE|COPY|DEFAULT}, LOCK={choice:SHARED|EXCLUSIVE|DEFAULT|NONE}
w=0.02 [ddl] ALTER TABLE {table} FORCE, ALGORITHM={choice:INPLACE|COPY}
w=0.02 [ddl] OPTIMIZE TABLE {table}
w=0.2  [ddl] ANALYZE TABLE {table}

-- searches, in the shapes of the C++ select_vector_ann(): the query vector is
-- random, an existing row, clustered, zero, NULL or of the wrong dimension;
-- metrics include the ones the index cannot serve; filters, hints, joins,
-- subqueries, user variables and prepared statements. Lines with ";" run their
-- statements in order on one session (run_in: runner only).
w=50   [search] SELECT id FROM {table} {index_hint} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=8    [search] SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector:row}, {metric}) {limit}
w=6    [search] SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector:cluster}, {metric}) {limit}
w=0.5  [search] SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector:zero}, {metric}) {limit}
w=0.5  [search] SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector:null}, {metric}) {limit}
w=0.5  [search] SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector:wrongdim}, {metric}) {limit}
w=0.5  [search] SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector:normal}, {metric}) {limit}
w=5    [search] SELECT id FROM {table} ORDER BY DISTANCE({vector}, {column:vector}, {metric}) {limit}
w=25   [search] SELECT id FROM {table} FORCE INDEX ({index:vector}) ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=5    [search] SELECT * FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=5    [search] SELECT id, FROM_VECTOR({column:vector}) FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=8    [search] SELECT id, DISTANCE({column:vector}, {vector}, {metric}) AS dist FROM {table} ORDER BY {choice:dist|2} {limit}
w=4    [search] SELECT id FROM {table} WHERE id {choice:>|<|>=} {id} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=3    [search] SELECT id FROM {table} WHERE id BETWEEN {id} AND {id} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=3    [search] SELECT id, DISTANCE({column:vector}, {vector}, 'euclidean') AS d FROM {table} WHERE n = {int:1-100} ORDER BY d {limit}
w=2    [search] SELECT id FROM {table} WHERE DISTANCE({column:vector}, {vector}, {metric}) < {int:1-300} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=1.5  [search] SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) DESC {limit}
w=1.5  [search] SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric})
w=0.5  [search] SELECT DISTINCT id, DISTANCE({column:vector}, {vector}, {metric}) AS dist FROM {table} ORDER BY dist {limit}
w=0.5  [search] SELECT id, COUNT(*), MIN(DISTANCE({column:vector}, {vector}, {metric})) AS dist FROM {table} GROUP BY id ORDER BY dist {limit}
w=0.5  [search] SELECT id, ROW_NUMBER() OVER () AS rn FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=1.5  [search] SELECT /*+ NO_INDEX({table}) */ id FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=3    [search] SELECT /*+ SET_VAR(innodb_hnsw_ef_search = {int:1-2000}) */ id FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=2    [search] SELECT a.id FROM {table} a JOIN {other_table} b ON a.id = b.id ORDER BY DISTANCE(a.{column:vector}, {vector}, {metric}) {limit}
w=1    [search] SELECT a.id FROM {table} a STRAIGHT_JOIN {other_table} b ON a.id = b.id ORDER BY DISTANCE(a.{column:vector}, {vector}, {metric}) {limit}
w=1    [search] SELECT a.id FROM {table} a LEFT JOIN {other_table} b ON a.id = b.id ORDER BY DISTANCE(a.{column:vector}, {vector}, {metric}) {limit}
w=1.5  [search] SELECT * FROM (SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}) AS sq
w=1.5  [search] SELECT COUNT(*) FROM (SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}) AS sq
w=1    [search] SELECT id FROM {table} WHERE id IN (SELECT * FROM (SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}) AS sq)
w=1    [search] SELECT (SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) LIMIT 1)
w=2    [search] SET @ann_q = {vector}; SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, @ann_q, {metric}) {limit}
w=2    [search] SET @ann_q = {vector}; PREPARE ann_s FROM 'SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, ?, ''{metric:bare}'') {limit}'; EXECUTE ann_s USING @ann_q; EXECUTE ann_s USING @ann_q; DEALLOCATE PREPARE ann_s
w=2    [search] SELECT COUNT(*) FROM {table}
w=5    [search] SET SESSION innodb_hnsw_ef_search = {int:1-1000}

-- fx_vecodd (isolated): statements that damage a table for everything else, on
-- purpose. VECTOR(n) holds up to n dimensions, so a shorter vector is accepted
-- without an index and then breaks every full-scan DISTANCE() (1210) and index
-- build (7040); extreme values make distances overflow and the checks refuse
-- such tables; MODIFY of the dimension keeps the old rows; INSERT IGNORE of a
-- too-long vector stores a 0-byte value (known bug: DISTANCE() then fails with
-- 6138, which stays UNEXPECTED until fixed).
w=3    [odd] INSERT INTO {table:fx_vecodd} (v, n) VALUES ({vector}, {int:1-100})
w=1    [odd] INSERT IGNORE INTO {table:fx_vecodd} (v, n) VALUES ({vector:wrongdim}, {int:1-100})
w=1    [odd] INSERT INTO {table:fx_vecodd} (v, n) VALUES ({vector:wrongdim}, {int:1-100})
w=1    [odd] INSERT INTO {table:fx_vecodd} (v, n) VALUES ({vector:extreme}, {int:1-100})
w=0.3  [odd] ALTER TABLE {table:fx_vecodd} MODIFY {column:vector} VECTOR({choice:4|8|16}) NOT NULL
w=0.3  [odd] ALTER TABLE {table:fx_vecodd} ADD VECTOR KEY vk ({column:vector}) TYPE hnsw (M = {int:4-24}, metric = euclidean)
w=0.3  [odd] ALTER TABLE {table:fx_vecodd} DROP INDEX {index:vector}
w=2    [odd] SELECT id FROM {table:fx_vecodd} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=0.5  [odd] INSERT INTO {table:fx_vecodd} (v, n) SELECT v, n FROM {table:fx_vecodd} WHERE id > {id} ORDER BY id LIMIT 5
w=0.2  [odd] TRUNCATE TABLE {table:fx_vecodd}

-- empty a table now and then, so the graph is rebuilt from nothing
w=0.02 [ddl] TRUNCATE TABLE {table}

-- pstress's tables: the same search shapes on pstress's own vector tables (tt_N_v), read only;
-- all blanks of a line refer to one pstress table, so the joins are self-joins.
-- {pk} is the table's primary key (pstress: ipkey).
w=50   SELECT {pk} FROM {pstress_table:has=vector} {index_hint} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=8    SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector:row}, {metric}) {limit}
w=6    SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector:cluster}, {metric}) {limit}
w=0.5  SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector:zero}, {metric}) {limit}
w=0.5  SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector:null}, {metric}) {limit}
w=0.5  SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector:wrongdim}, {metric}) {limit}
w=0.5  SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector:normal}, {metric}) {limit}
w=5    SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({vector}, {column:vector}, {metric}) {limit}
w=25   SELECT {pk} FROM {pstress_table:has=vector} FORCE INDEX ({index:vector}) ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=5    SELECT * FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=5    SELECT {pk}, FROM_VECTOR({column:vector}) FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=8    SELECT {pk}, DISTANCE({column:vector}, {vector}, {metric}) AS dist FROM {pstress_table:has=vector} ORDER BY {choice:dist|2} {limit}
w=4    SELECT {pk} FROM {pstress_table:has=vector} WHERE {pk} {choice:>|<|>=} {id} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=3    SELECT {pk} FROM {pstress_table:has=vector} WHERE {pk} BETWEEN {id} AND {id} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=3    SELECT {pk}, DISTANCE({column:vector}, {vector}, 'euclidean') AS d FROM {pstress_table:has=vector} WHERE {column:int} = {int:1-100} ORDER BY d {limit}
w=2    SELECT {pk} FROM {pstress_table:has=vector} WHERE DISTANCE({column:vector}, {vector}, {metric}) < {int:1-300} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=1.5  SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) DESC {limit}
w=1.5  SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric})
w=0.5  SELECT DISTINCT {pk}, DISTANCE({column:vector}, {vector}, {metric}) AS dist FROM {pstress_table:has=vector} ORDER BY dist {limit}
w=0.5  SELECT {pk}, COUNT(*), MIN(DISTANCE({column:vector}, {vector}, {metric})) AS dist FROM {pstress_table:has=vector} GROUP BY {pk} ORDER BY dist {limit}
w=0.5  SELECT {pk}, ROW_NUMBER() OVER () AS rn FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=1.5  SELECT /*+ NO_INDEX({pstress_table:has=vector}) */ {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=3    SELECT /*+ SET_VAR(innodb_hnsw_ef_search = {int:1-2000}) */ {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}
w=2    SELECT a.{pk} FROM {pstress_table:has=vector} a JOIN {pstress_table:has=vector} b ON a.{pk} = b.{pk} ORDER BY DISTANCE(a.{column:vector}, {vector}, {metric}) {limit}
w=1    SELECT a.{pk} FROM {pstress_table:has=vector} a STRAIGHT_JOIN {pstress_table:has=vector} b ON a.{pk} = b.{pk} ORDER BY DISTANCE(a.{column:vector}, {vector}, {metric}) {limit}
w=1    SELECT a.{pk} FROM {pstress_table:has=vector} a LEFT JOIN {pstress_table:has=vector} b ON a.{pk} = b.{pk} ORDER BY DISTANCE(a.{column:vector}, {vector}, {metric}) {limit}
w=1.5  SELECT * FROM (SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}) AS sq
w=1.5  SELECT COUNT(*) FROM (SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}) AS sq
w=1    SELECT {pk} FROM {pstress_table:has=vector} WHERE {pk} IN (SELECT * FROM (SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) {limit}) AS sq)
w=1    SELECT (SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector}, {metric}) LIMIT 1)
w=2    SET @ann_q = {vector}; SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, @ann_q, {metric}) {limit}
w=2    SELECT COUNT(*) FROM {pstress_table:has=vector}
w=5    [search] SET SESSION innodb_hnsw_ef_search = {int:1-1000}
