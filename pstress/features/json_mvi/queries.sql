-- EXPERIMENT: JSON multi-valued indexes. Blanks: ext/pstress_ext/template.py and
-- this folder's blanks.py ({json_doc}, {json_doc:odd}, {tag}, {tag_list}, {name}, {free_mv}).
-- The searches spell the path as doc->'$.tags' / doc->'$.names', the same as
-- the index definitions, so the optimizer can use the index.

-- ===== rows
w=20   [rows] INSERT INTO {table} (doc, n) VALUES ({json_doc}, {int:1-100})
w=4    [rows,odd] INSERT INTO {table} (doc, n) VALUES ({json_doc:odd}, {int:1-100})
w=6    [rows] UPDATE {table} SET doc = {json_doc} WHERE {pk} = {id}
w=1    [rows,odd] UPDATE {table} SET doc = {json_doc:odd} WHERE {pk} = {id}
w=5    [rows] UPDATE {table} SET doc = JSON_ARRAY_APPEND(doc, '$.tags', {tag}) WHERE {pk} = {id}
w=4    [rows] UPDATE {table} SET doc = JSON_REMOVE(doc, '$.tags[0]') WHERE {pk} = {id}
w=3    [rows] UPDATE {table} SET doc = JSON_SET(doc, '$.tags', {tag_list}) WHERE {pk} = {id}
w=2    [rows] UPDATE {table} SET doc = JSON_SET(doc, '$.names', JSON_ARRAY({name}, {name})) WHERE {pk} = {id}
w=2    [rows] UPDATE {table} SET n = {int:1-100} WHERE {pk} = {id}
w=2    [rows] UPDATE {table} SET doc = JSON_ARRAY_APPEND(doc, '$.tags', {tag}) WHERE {tag} MEMBER OF (doc->'$.tags') LIMIT {int:1-3}
w=8    [rows] DELETE FROM {table} WHERE {pk} = {id}
w=2    [rows] DELETE FROM {table} WHERE {tag} MEMBER OF (doc->'$.tags') LIMIT {int:1-3}

-- ===== searches
w=10   [search] SELECT {pk} FROM {table} WHERE {tag} MEMBER OF (doc->'$.tags') {limit}
w=6    [search] SELECT {pk} FROM {table} WHERE JSON_CONTAINS(doc->'$.tags', {tag_list}) {limit}
w=6    [search] SELECT {pk} FROM {table} WHERE JSON_OVERLAPS(doc->'$.tags', {tag_list}) {limit}
w=4    [search] SELECT COUNT(*) FROM {table:fx_mvi1} WHERE {name} MEMBER OF (doc->'$.names')
w=4    [search] SELECT {pk} FROM {table:fx_mvi2} WHERE n = {int:1-100} AND {tag} MEMBER OF (doc->'$.tags')
w=2    [search] SELECT {pk} FROM {table:fx_mvi2} WHERE n BETWEEN {int:1-50} AND {int:50-100} AND JSON_OVERLAPS(doc->'$.tags', {tag_list}) ORDER BY {pk} {limit}
w=2    [search] SELECT a.{pk}, b.{pk} FROM {table} a JOIN {other_table} b ON JSON_OVERLAPS(a.doc->'$.tags', b.doc->'$.tags') WHERE a.{pk} = {id} LIMIT 10
w=2    [search] SET @t = {tag}; PREPARE mv FROM 'SELECT COUNT(*) FROM {table} WHERE ? MEMBER OF (doc->''$.tags'')'; EXECUTE mv USING @t; DEALLOCATE PREPARE mv

-- ===== index DDL and maintenance: rare. Each ADD INDEX rebuilds the index while
-- the other lines wait on the table; at 8x these weights (first run, 831443)
-- about 200 ran in 60 s and fx_mvi3 was almost always being altered.
w=0.04 [ddl] ALTER TABLE {table:fx_mvi3} ADD INDEX mv_x{free_mv} ((CAST(doc->'$.tags' AS UNSIGNED ARRAY)))
w=0.015 [ddl] ALTER TABLE {table:fx_mvi3} ADD INDEX mv_x{free_mv} (n, (CAST(doc->'$.tags' AS UNSIGNED ARRAY)))
w=0.015 [ddl] ALTER TABLE {table:fx_mvi3} ADD INDEX mv_x{free_mv} ((CAST(doc->'$.names' AS CHAR(20) ARRAY)))
w=0.04 [ddl] ALTER TABLE {table:fx_mvi3} DROP INDEX mv_x{int:1-3}
w=0.01 [ddl] OPTIMIZE TABLE {table}
w=0.005 [ddl] TRUNCATE TABLE {table}
