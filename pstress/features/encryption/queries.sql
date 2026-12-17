-- Random statements for the encryption feature. Blanks: see features/README.md.
-- About 4 threads x 1000 statements/s; the weights add up to about 150, so
-- w=1 is roughly 25 runs per second and w=0.05 roughly one per second.

-- rows
w=50   [rows]  INSERT INTO {table} (c, n) VALUES (REPEAT('{choice:a|b|c|d}', {int:1-200}), {int:1-100})
w=20   [rows]  UPDATE {table} SET c = REPEAT('{choice:x|y|z}', {int:1-200}), n = {int:1-100} WHERE id = {id}
w=15   [rows]  DELETE FROM {table} WHERE id = {id}
w=30   [rows]  SELECT COUNT(*), SUM(n) FROM {table} WHERE n = {int:1-100}
w=10   [rows]  SELECT * FROM {table} WHERE id = {id}

-- data at rest (prototype): a known string the check encrypted_files_hide_rows
-- looks for in the tablespace files; it must never show in an encrypted one
w=5    [rows]  INSERT INTO {table} (c, n) VALUES (CONCAT('FXPLAINMARK7Q', REPEAT('m', {int:1-50})), {int:1-100})

-- table encryption: every change rebuilds the table
w=0.5  [ddl]   ALTER TABLE {table} ENCRYPTION='{choice:Y|N}'
w=0.2  [ddl]   ALTER TABLE {table} ENCRYPTION='{choice:Y|N}', ALGORITHM={choice:COPY|INPLACE|DEFAULT}

-- the general tablespace: move tables in and out, flip its encryption
w=0.2  [ddl]   ALTER TABLE {table} TABLESPACE fx_enc_ts ENCRYPTION='Y'
w=0.1  [ddl]   ALTER TABLE {table} TABLESPACE fx_enc_ts
w=0.3  [ddl]   ALTER TABLE {table} TABLESPACE innodb_file_per_table ENCRYPTION='{choice:Y|N}'
w=0.1  [ddl]   ALTER TABLESPACE fx_enc_ts ENCRYPTION='{choice:Y|N}'

-- page compression together with encryption (punch holes on encrypted pages)
w=0.1  [ddl]   ALTER TABLE {table} COMPRESSION='{choice:zlib|lz4|none}'
w=0.05 [ddl]   OPTIMIZE TABLE {table}

-- keys
w=0.1  [keys]  ALTER INSTANCE ROTATE INNODB MASTER KEY

-- log encryption (prototype): redo, undo and binlog encryption switched while
-- everything runs; mostly ON so the check encrypted_logs_hide_rows gets ON windows
w=0.1  [log_switch] SET GLOBAL innodb_redo_log_encrypt = {choice:ON|ON|OFF}
w=0.1  [log_switch] SET GLOBAL innodb_undo_log_encrypt = {choice:ON|ON|OFF}
w=0.1  [log_switch] SET GLOBAL binlog_encryption = {choice:ON|ON|OFF}
w=0.05 [keys]  ALTER INSTANCE ROTATE BINLOG MASTER KEY
w=0.05 [log_switch] FLUSH BINARY LOGS

-- [heavy]: statements that make InnoDB encrypt, decrypt or re-encrypt many
-- pages at once (from the encryption_load experiment). Off by default
-- (weights: in feature.yaml); a load test turns them on with
-- FEATURE_WEIGHTS=encryption.heavy=1 (about a quarter of the feature's lines),
-- or more, e.g. encryption.heavy=3,encryption.rows=0.3 for mostly heavy lines.
-- bulk and range writes: many pages, redo and undo to encrypt
w=10   [heavy] INSERT INTO {table} (c, n) SELECT REPEAT('{choice:e|f|g}', {int:50-200}), n FROM {table} ORDER BY id DESC LIMIT {int:10-100}
w=8    [heavy] UPDATE {table} SET c = REPEAT('{choice:u|v|w}', {int:50-200}) WHERE n BETWEEN {int:1-50} AND {int:51-100}
w=4    [heavy] DELETE FROM {table} WHERE n BETWEEN {int:1-90} AND {int:91-100}
-- scans: every page read and decrypted
w=10   [heavy] SELECT COUNT(*), SUM(n), SUM(LENGTH(c)) FROM {table}
w=5    [heavy] SELECT n, COUNT(*) FROM {table} FORCE INDEX (kn) GROUP BY n
-- pstress's own tables (a feature may only read them or OPTIMIZE/ANALYZE/CHECK,
-- pstress_ext/guard.py): rewrite every page of the encrypted ones, scan them while pstress writes
w=0.3  [heavy] OPTIMIZE TABLE {pstress_table:not=partitioned}
w=4    [heavy] SELECT COUNT(*) FROM {pstress_table}
-- the general tablespace move, undoing page compression first so it can succeed (1478)
w=0.2  [heavy] ALTER TABLE {table} COMPRESSION='none' /*fx:step*/ ALTER TABLE {table} TABLESPACE fx_enc_ts ENCRYPTION='Y'
