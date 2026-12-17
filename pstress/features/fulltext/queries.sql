-- Random statements for the fulltext feature. Blanks: ext/pstress_ext/template.py
-- and this folder's blanks.py ({words}, {ft_query:boolean|natural}, {free_suffix}).
-- [tag] after w= (optional): a weight the run config can change, e.g.
-- FEATURE_WEIGHTS=fulltext.ddl=3 runs the [ddl] lines 3x as often.
--
-- Statements that rebuild a table (the first FULLTEXT index on a table adds the
-- hidden FTS_DOC_ID column; OPTIMIZE TABLE) block pstress's threads on that
-- table while they run, so they are kept rare: in the tolerance experiment
-- frequent ones cut pstress's own statements to 41%.

-- ===== own tables: rows (all three tables have `body`)
w=20   [rows] INSERT INTO {table} (body) VALUES ({words})
w=4    [rows] INSERT INTO {table} (body) VALUES ({words:cjk})
w=6    [rows] INSERT INTO {table:fx_fts1} (title, body, n) VALUES ({words}, {words}, {int:1-100})
-- fx_fts3 has its own FTS_DOC_ID: InnoDB then requires every UPDATE of an
-- indexed column to also give the row a new, higher FTS_DOC_ID ("Invalid
-- InnoDB FTS Doc ID" otherwise), so its updates do that
w=4    [rows] UPDATE {table:fx_fts1} SET body = {words} WHERE {pk} = {id}
w=4    [rows] UPDATE {table:fx_fts2} SET body = {words} WHERE {pk} = {id}
w=3    [rows] UPDATE {table:fx_fts3} SET body = {words}, FTS_DOC_ID = (SELECT m FROM (SELECT MAX(FTS_DOC_ID) + 1 AS m FROM fx_fts3) AS x) WHERE FTS_DOC_ID = {id}
w=2    [rows] UPDATE {table:fx_fts1} SET body = CONCAT(body, ' ', {words}) WHERE {pk} = {id}
w=2    [rows] UPDATE {table:fx_fts2} SET body = CONCAT(body, ' ', {words}) WHERE {pk} = {id}
w=8    [rows] DELETE FROM {table} WHERE {pk} = {id}
w=2    [rows] DELETE FROM {table} WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:boolean} IN BOOLEAN MODE) LIMIT {int:1-5}
w=2    [rows] UPDATE {table:fx_fts1} SET n = n + 1 WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:natural})

-- ===== own tables: searches
w=10   [search] SELECT {pk} FROM {table} WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:boolean} IN BOOLEAN MODE) {limit}
w=8    [search] SELECT {pk}, MATCH({index_columns:fulltext}) AGAINST({ft_query:natural}) AS score FROM {table} WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:natural}) ORDER BY score DESC {limit}
w=1    [search] SELECT COUNT(*) FROM {table} WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:natural} WITH QUERY EXPANSION)
w=2    [search] SELECT COUNT(*) FROM {table:fx_fts1} WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:boolean} IN BOOLEAN MODE) AND n > {int:1-100}
w=2    [search] SET @fq = {ft_query:boolean}; PREPARE fts FROM 'SELECT COUNT(*) FROM {table} WHERE MATCH({index_columns:fulltext}) AGAINST(? IN BOOLEAN MODE)'; EXECUTE fts USING @fq; DEALLOCATE PREPARE fts

-- ===== own tables: index DDL and maintenance (small tables, still rare)
w=0.2  [ddl] ALTER TABLE {table} ADD FULLTEXT INDEX ft_x{free_suffix:ft_x} (body)
w=0.1  [ddl] ALTER TABLE {table} ADD FULLTEXT INDEX ft_x{free_suffix:ft_x} (body) WITH PARSER ngram
w=0.2  [ddl] ALTER TABLE {table} DROP INDEX ft_x{int:1-3}
w=0.05 [ddl] OPTIMIZE TABLE {table}
w=0.02 [ddl] TRUNCATE TABLE {table}

-- ===== pstress's tables: our fx_ft indexes (rare: the first one rebuilds the table).
-- The first two lines give a FULLTEXT index to tables that have none of ours (pstress
-- drops and re-creates tables all the time, which takes our indexes with them), so
-- their weight sets how many of pstress's tables carry one, like C++ --fulltext-prob.
-- (The feeder writes at most one schema change per table per feed file, so these
-- weights are about 3x what one copy needs to run often enough.)
-- Partitioned tables cannot have one; compressed columns are never offered.
-- The framework makes these index lines repeat-safe (pstress may run a feed
-- line twice): see "Repeat-safe index DDL" in features/README.md.
-- Drops always succeed, so they are rarer than adds: indexes live long enough
-- for searches and pstress's DML.
w=1.2  [ddl] ALTER TABLE {pstress_table:no=fulltext,not=partitioned} ADD FULLTEXT INDEX fx_ft{free_suffix:fx_ft} ({columns:text:1-2})
w=0.45 [ddl] ALTER TABLE {pstress_table:no=fulltext,not=partitioned} ADD FULLTEXT INDEX fx_ft{free_suffix:fx_ft} ({column:text}) WITH PARSER ngram
w=0.3  [ddl] ALTER TABLE {pstress_table:has=fulltext,not=partitioned} ADD FULLTEXT INDEX fx_ft{free_suffix:fx_ft} ({columns:text:1-2})
w=0.3  [ddl] ALTER TABLE {pstress_table:has=fulltext} DROP INDEX {index:fulltext}

-- ===== pstress's tables: words into the indexed columns (the comment makes
-- {column:text} pick a column of that index), and into any text column.
-- pstress drops primary keys as it goes (most of its tables have none after a
-- while), so rows are picked with ORDER BY RAND(), not by key; its tables are small
w=12   [rows] UPDATE {pstress_table} SET {column:text} = {words} ORDER BY RAND() LIMIT {int:1-3} /* {index:fulltext} */
w=3    [rows] UPDATE {pstress_table} SET {column:text} = {words} ORDER BY RAND() LIMIT {int:1-3}
w=2    [rows] UPDATE {pstress_table} SET {column:text} = {words} WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:boolean} IN BOOLEAN MODE) LIMIT 3

-- ===== pstress's tables: searches
w=10   [search] SELECT {column:text} FROM {pstress_table} WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:boolean} IN BOOLEAN MODE) {limit}
w=6    [search] SELECT MATCH({index_columns:fulltext}) AGAINST({ft_query:natural}) AS score FROM {pstress_table} WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:natural}) ORDER BY score DESC {limit}
w=0.5  [search] SELECT COUNT(*) FROM {pstress_table} WHERE MATCH({index_columns:fulltext}) AGAINST({ft_query:natural} WITH QUERY EXPANSION)

-- ===== maintenance and INFORMATION_SCHEMA (global settings: brief, and reset)
w=0.05 [maintenance] SET GLOBAL innodb_optimize_fulltext_only = ON; OPTIMIZE TABLE {pstress_table:has=fulltext}; SET GLOBAL innodb_optimize_fulltext_only = OFF
w=0.05 [maintenance] SET GLOBAL innodb_optimize_fulltext_only = OFF
w=0.3  [maintenance] ANALYZE TABLE {pstress_table:has=fulltext}
-- The two INNODB_FT_* lines below carry the tag [innodb_ft_tables], which is OFF by
-- default (feature.yaml): reading INNODB_FT_INDEX_TABLE / _DELETED / _BEING_DELETED /
-- _CONFIG crashes the server (pars0pars.cc:745, sym_node->table != nullptr) when an
-- FTS auxiliary table cannot be opened, e.g. after pstress's DISCARD TABLESPACE, so
-- nearly every run ended on that known bug. Upstream MySQL 9.7.1 has it too.
-- Test a fix with --weight fulltext.innodb_ft_tables=1
-- (FEATURE_WEIGHTS=fulltext.innodb_ft_tables=1).
w=0.5  [innodb_ft_tables,maintenance] SET GLOBAL innodb_ft_aux_table = CONCAT(DATABASE(), '/{pstress_table:has=fulltext}'); SELECT COUNT(*) FROM information_schema.{choice:INNODB_FT_INDEX_TABLE|INNODB_FT_INDEX_CACHE|INNODB_FT_DELETED|INNODB_FT_BEING_DELETED|INNODB_FT_CONFIG}
w=0.5  [innodb_ft_tables,maintenance] SET GLOBAL innodb_ft_aux_table = CONCAT(DATABASE(), '/{table}'); SELECT COUNT(*) FROM information_schema.{choice:INNODB_FT_INDEX_TABLE|INNODB_FT_INDEX_CACHE|INNODB_FT_DELETED|INNODB_FT_BEING_DELETED|INNODB_FT_CONFIG}
