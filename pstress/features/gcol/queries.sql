-- EXPERIMENT: generated columns and indexes on expressions. Blanks:
-- ext/pstress_ext/template.py and this folder's blanks.py ({word}, {doc},
-- {doc:odd}, {gexpr}, {gcol_def}, {free_gcol}, {gcol}, {free_fidx}).
-- Every table has a, b INT, s VARCHAR(30), j JSON; the generated values follow
-- from them, so only the base columns are written.

-- ===== rows
w=20   [rows] INSERT INTO {table} (a, b, s, j) VALUES ({int:-100-1000}, {int:-100-1000}, {word}, {doc})
w=3    [rows] INSERT INTO {table} (a, b, s, j) VALUES ({int:-100-1000}, {int:-100-1000}, {word}, {doc}), ({int:-100-1000}, {int:-100-1000}, {word}, {doc}), ({int:-100-1000}, {int:-100-1000}, {word}, {doc})
w=3    [rows,odd] INSERT INTO {table} (a, b, s, j) VALUES ({choice:NULL|0|-1|2147483647}, {choice:NULL|0|-2147483648}, {choice:NULL|''|'   '}, {doc:odd})
w=6    [rows] UPDATE {table} SET a = {int:-100-1000} WHERE id = {id}
w=4    [rows] UPDATE {table} SET b = b + {int:1-50}, s = {word} WHERE id = {id}
w=3    [rows] UPDATE {table} SET j = {doc} WHERE id = {id}
w=1    [rows,odd] UPDATE {table} SET j = {doc:odd} WHERE id = {id}
w=2    [rows] UPDATE {table} SET j = JSON_SET(j, '$.x', {int:-50-500}) WHERE id = {id}
w=2    [rows] UPDATE {table} SET a = a + 1 WHERE a BETWEEN {int:0-400} AND {int:400-1000} LIMIT {int:1-5}
w=1    [rows,odd] UPDATE {table} SET a = NULL WHERE id = {id}
w=8    [rows] DELETE FROM {table} WHERE id = {id}
w=2    [rows] REPLACE INTO {table} (id, a, b, s, j) VALUES ({id}, {int:-100-1000}, {int:-100-1000}, {word}, {doc})
w=1    [rows] INSERT INTO {table} (id, a, b, s, j) VALUES ({id}, {int:0-1000}, {int:0-1000}, {word}, {doc}) ON DUPLICATE KEY UPDATE a = VALUES(a) + 1, s = VALUES(s)

-- ===== searches (through the indexes on generated columns and expressions)
w=6    [search] SELECT id, v_sum FROM {table:fx_gc1} WHERE v_sum BETWEEN {int:0-800} AND {int:800-2000}
w=4    [search] SELECT id FROM {table:fx_gc1} WHERE s_diff = {int:-1000-2000}
w=4    [search] SELECT id FROM {table:fx_gc1} WHERE v_up = UPPER({word})
w=4    [search] SELECT id FROM {table:fx_gc1} WHERE v_jx BETWEEN {int:-50-200} AND {int:200-500}
w=3    [search] SELECT COUNT(*) FROM {table:fx_gc1} WHERE s_jname = {word}
w=4    [search] SELECT id FROM {table:fx_gc1} WHERE LOWER(s) = LOWER({word})
w=3    [search] SELECT id FROM {table:fx_gc1} WHERE a DIV 7 = {int:0-140} AND b > {int:0-500}
w=4    [search] SELECT id FROM {table:fx_gc2} WHERE a = {int:-100-1000} AND v_sum > {int:0-1000}
w=3    [search] SELECT id FROM {table:fx_gc2} WHERE v_twice BETWEEN {int:0-1500} AND {int:1500-4000}
w=3    [search] SELECT id FROM {table:fx_gc2} WHERE ABS(a - b) < {int:1-100}
w=2    [search] SELECT s_len, COUNT(*) FROM {table:fx_gc2} GROUP BY s_len
w=3    [search] SELECT id FROM {table:fx_gc3} WHERE {gexpr} = {int:0-1000}
w=2    [search] SELECT {gcol} FROM {table:fx_gc3} ORDER BY {gcol} LIMIT 10

-- ===== DDL: rare; adding or dropping a column with its index, or an index on
-- an expression, rebuilds the table (see the AUTO_INCREMENT finding)
w=0.03 [ddl] ALTER TABLE {table:fx_gc3} ADD COLUMN {free_gcol} {gcol_def}
w=0.02 [ddl] ALTER TABLE {table:fx_gc3} ADD COLUMN {free_gcol} {gcol_def}, ADD INDEX k_{free_gcol} ({free_gcol})
w=0.02 [ddl] ALTER TABLE {table:fx_gc3} ADD INDEX k_{gcol} ({gcol})
w=0.03 [ddl] ALTER TABLE {table:fx_gc3} DROP COLUMN {gcol}
w=0.02 [ddl] ALTER TABLE {table:fx_gc3} MODIFY COLUMN {gcol} {gcol_def}
w=0.01 [ddl] ALTER TABLE {table:fx_gc3} ALGORITHM=INSTANT, ADD COLUMN {free_gcol} BIGINT AS ({gexpr}) VIRTUAL
w=0.03 [ddl] ALTER TABLE {table:fx_gc3} ADD INDEX {free_fidx} (({gexpr}))
w=0.01 [ddl] ALTER TABLE {table:fx_gc3} ADD INDEX {free_fidx} (({gexpr:str}))
w=0.03 [ddl] ALTER TABLE {table:fx_gc3} DROP INDEX f{int:1-3}
w=0.01 [ddl] ALTER TABLE {table:fx_gc1} DROP INDEX k_up, ADD INDEX k_up (v_up)
w=0.01 [ddl] ALTER TABLE {table:fx_gc2} ALTER INDEX k_twice INVISIBLE
w=0.01 [ddl] ALTER TABLE {table:fx_gc2} ALTER INDEX k_twice VISIBLE
w=0.01 [ddl] OPTIMIZE TABLE {table}

-- ===== pstress's own tables (tt_N), in pstress's threads and transactions:
-- read their generated columns, change the character columns those are made
-- from, and add/drop our own fx_ indexes on generated columns and expressions
-- (pstress's DML then has to keep them right; the checks judge them)
w=4    [pstress] SELECT {pgcol} FROM {pstress_table:has=generated} ORDER BY {pgcol} LIMIT 10
w=3    [pstress] SELECT {pgcol}, COUNT(*) FROM {pstress_table:has=generated} GROUP BY {pgcol} LIMIT 10
w=3    [pstress] SELECT * FROM {pstress_table:has=generated} ORDER BY {pgcol} LIMIT 3 FOR UPDATE
w=4    [pstress] UPDATE {pstress_table:has=generated} SET {column:text} = {word} ORDER BY RAND() LIMIT {int:1-3}
w=0.03 [pstress,ddl] ALTER TABLE {pstress_table:has=generated} ADD INDEX fx_g{int:1-3} ({pgcol:key})
w=0.03 [pstress,ddl] ALTER TABLE {pstress_table} ADD INDEX fx_e{int:1-3} (({pexpr}))
w=0.04 [pstress,ddl] ALTER TABLE {pstress_table} DROP INDEX {index:btree}
