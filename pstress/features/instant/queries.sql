-- EXPERIMENT: instant DDL. Blanks: ext/pstress_ext/template.py and this
-- folder's blanks.py ({inst_add}, {inst_col}, {inst_set}, {inst_rename}).
-- Instant DDL only changes metadata, so it can run often: the [ddl] weights
-- here are far higher than in other features.

-- ===== rows
w=20   [rows] INSERT INTO {table:fx_inst1} (a, s) VALUES ({int:0-1000}, {choice:'x'|'yy'|'zzz'|''})
w=20   [rows] INSERT INTO {table:fx_inst2} (a, s) VALUES ({int:0-1000}, {choice:'x'|'yy'|'zzz'|''})
w=4    [rows] INSERT INTO {table:fx_inst3} (a, s) VALUES ({int:0-1000}, 'old')
w=5    [rows] INSERT INTO {table:fx_inst1} SET a = {int:0-1000}, {inst_set}
w=5    [rows] INSERT INTO {table:fx_inst2} SET a = {int:0-1000}, {inst_set}
w=8    [rows] UPDATE {table:fx_inst1} SET {inst_set} WHERE id = {id}
w=8    [rows] UPDATE {table:fx_inst2} SET {inst_set} WHERE id = {id}
w=4    [rows] UPDATE {table:fx_inst2} SET a = a + 1, {inst_set} WHERE a BETWEEN {int:0-500} AND {int:500-1000} LIMIT {int:1-5}
w=4    [rows] UPDATE {table:fx_inst1} SET s = REPEAT('w', {int:0-20}) WHERE id = {id}
w=6    [rows] DELETE FROM {table:fx_inst1} WHERE id = {id}
w=6    [rows] DELETE FROM {table:fx_inst2} WHERE id = {id}
w=2    [rows] REPLACE INTO {table:fx_inst2} (id, a, s) VALUES ({id}, {int:0-1000}, 'r')

-- ===== reads
w=6    [read] SELECT * FROM {table} WHERE id = {id}
w=4    [read] SELECT {inst_col}, COUNT(*) FROM {table} GROUP BY {inst_col} ORDER BY 2 DESC LIMIT 5
w=3    [read] SELECT id FROM {table} WHERE {inst_col} IS NOT NULL ORDER BY id DESC LIMIT 10
w=2    [read] CHECKSUM TABLE {table}

-- ===== DDL
w=0.6  [ddl] ALTER TABLE {table} ALGORITHM=INSTANT, {inst_add}
w=0.15 [ddl] ALTER TABLE {table} ALGORITHM=INSTANT, {inst_add}, {inst_add}
w=0.4  [ddl] ALTER TABLE {table} ALGORITHM=INSTANT, DROP COLUMN {inst_col}
w=0.15 [ddl] ALTER TABLE {table} ALGORITHM=INSTANT, RENAME COLUMN {inst_rename}
-- fx_inst3 is never rebuilt, so its row versions only grow (to the limit)
w=0.03 [ddl] ALTER TABLE {table:fx_inst1} FORCE
w=0.03 [ddl] ALTER TABLE {table:fx_inst2} FORCE
w=0.02 [ddl] OPTIMIZE TABLE {table:fx_inst1}
w=0.05 [ddl] ALTER TABLE {table:fx_inst2} ADD INDEX k_{inst_col} ({inst_col})
w=0.05 [ddl] ALTER TABLE {table:fx_inst2} DROP INDEX k_{inst_col}
