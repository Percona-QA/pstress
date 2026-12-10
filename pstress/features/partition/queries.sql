-- EXPERIMENT: partitioning correctness. Blanks: ext/pstress_ext/template.py and
-- this folder's blanks.py ({colour}, {day}, {part}, {reorg}, {list_add}, {range_add}).
-- Every table has k INT, s VARCHAR(10), d DATE, v INT, so any row line fits any
-- table; each table is partitioned on a different one of k, s, d.

-- ===== rows (UPDATEs of k, s and d move rows between partitions)
w=20   [rows] INSERT INTO {table} (k, s, d, v) VALUES ({int:0-4999}, {colour}, {day}, {int:1-100})
w=3    [rows] INSERT INTO {table} (k, s, d, v) VALUES ({int:0-4999}, {colour}, {day}, {int:1-100}), ({int:0-4999}, {colour}, {day}, {int:1-100}), ({int:0-4999}, {colour}, {day}, {int:1-100})
w=6    [rows] UPDATE {table} SET k = {int:0-4999} WHERE id = {id}
w=4    [rows] UPDATE {table} SET s = {colour} WHERE id = {id}
w=4    [rows] UPDATE {table} SET d = {day} WHERE id = {id}
w=3    [rows] UPDATE {table} SET k = k + {int:1-1500}, v = v + 1 WHERE k BETWEEN {int:0-2500} AND {int:2500-4999} LIMIT {int:1-5}
w=8    [rows] DELETE FROM {table} WHERE id = {id}
w=2    [rows] DELETE FROM {table:fx_part1} PARTITION ({part}) WHERE v < {int:1-10}
w=2    [rows] UPDATE {table:fx_part3} PARTITION ({part}) SET v = v + 1 WHERE id = {id}
w=4    [rows] INSERT INTO {table:fx_partx} (k, s, d, v) VALUES ({int:0-999}, {colour}, {day}, {int:1-100})
w=2    [rows] DELETE FROM {table:fx_partx} WHERE k >= {int:500-1000}

-- ===== searches the optimizer can prune, and explicit partition selection
w=8    [search] SELECT id FROM {table} WHERE k BETWEEN {int:0-2500} AND {int:2500-4999} {limit}
w=6    [search] SELECT COUNT(*) FROM {table} WHERE k = {int:0-4999}
w=6    [search] SELECT id FROM {table} WHERE s IN ({colour}, {colour})
w=6    [search] SELECT COUNT(*) FROM {table} WHERE d BETWEEN {day} AND {day}
w=4    [search] SELECT COUNT(*) FROM {table:fx_part1} PARTITION ({part})
w=4    [search] SELECT * FROM {table:fx_part3} PARTITION ({part}) WHERE v > {int:1-100} LIMIT 10
w=3    [search] SELECT s, COUNT(*) FROM {table:fx_part2} PARTITION ({part}, {part}) GROUP BY s
w=2    [search] SELECT a.id, b.id FROM {table} a JOIN {other_table} b ON a.k = b.k WHERE a.k BETWEEN {int:0-2500} AND {int:2500-4999} LIMIT 10

-- ===== partition DDL: rare (each one rebuilds partitions while the other
-- lines wait on the table)
w=0.04 [ddl] ALTER TABLE {table:fx_part1} REORGANIZE PARTITION {reorg}
w=0.04 [ddl] ALTER TABLE {table:fx_part3} REORGANIZE PARTITION {reorg}
w=0.03 [ddl] ALTER TABLE {table:fx_part2} REORGANIZE PARTITION {reorg}
w=0.02 [ddl] ALTER TABLE {table:fx_part2} ADD PARTITION ({list_add})
w=0.01 [ddl] ALTER TABLE {table:fx_part2} DROP PARTITION {part}
w=0.01 [ddl] ALTER TABLE {table:fx_part1} DROP PARTITION {part}
w=0.01 [ddl] ALTER TABLE {table:fx_part1} ADD PARTITION ({range_add})
w=0.01 [ddl] ALTER TABLE {table:fx_part3} ADD PARTITION ({range_add})
w=0.02 [ddl] ALTER TABLE {table:fx_part4} ADD PARTITION PARTITIONS {int:1-2}
w=0.02 [ddl] ALTER TABLE {table:fx_part4} COALESCE PARTITION 1
w=0.01 [ddl] ALTER TABLE {table:fx_part1} TRUNCATE PARTITION {part}
w=0.01 [ddl] ALTER TABLE {table:fx_part3} TRUNCATE PARTITION {part}
w=0.03 [ddl] ALTER TABLE {table:fx_part1} EXCHANGE PARTITION {part:first} WITH TABLE fx_partx
w=0.01 [ddl] ALTER TABLE {table:fx_part1} REBUILD PARTITION {part}
w=0.01 [ddl] ALTER TABLE {table:fx_part4} REBUILD PARTITION {part}
w=0.01 [ddl] ALTER TABLE {table:fx_part3} OPTIMIZE PARTITION {part}
w=0.01 [ddl] ALTER TABLE {table:fx_part2} ANALYZE PARTITION {part}

-- ===== pstress's own partitioned tables (tt_N_p: RANGE, LIST, HASH or KEY on
-- ip_col): reads only (pstress owns their rows and partitions; guard.py), run
-- in pstress's threads and transactions, next to pstress's own writes there
w=8    [pstress] SELECT COUNT(*) FROM {pstress_table:is=partitioned} WHERE ip_col = {pval}
w=6    [pstress] SELECT COUNT(*) FROM {pstress_table:is=partitioned} WHERE ip_col BETWEEN {pval} AND {pval}
w=6    [pstress] SELECT COUNT(*) FROM {pstress_table:is=partitioned} WHERE ip_col IN ({pval}, {pval}, {pval})
w=4    [pstress] SELECT * FROM {pstress_table:is=partitioned} WHERE ip_col = {pval} FOR UPDATE
w=4    [pstress] SELECT COUNT(*) FROM {pstress_table:is=partitioned} PARTITION ({part})
w=0.02 [pstress] ANALYZE TABLE {pstress_table:is=partitioned}
