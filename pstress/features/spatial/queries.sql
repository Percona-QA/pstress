-- EXPERIMENT: spatial (GIS). Blanks: ext/pstress_ext/template.py and this
-- folder's blanks.py ({point}, {point:geo}, {shape}, {shape:odd}, {window},
-- {window:geo}). fx_geo3 is geographic (SRID 4326), so its lines are its own;
-- a shape with another SRID than the column is refused (3643).

-- ===== rows
w=12   [rows] INSERT INTO {table:fx_geo1} (g, n) VALUES ({point}, {int:1-100})
w=12   [rows] INSERT INTO {table:fx_geo2} (g, n) VALUES ({shape}, {int:1-100})
w=3    [rows,odd] INSERT INTO {table:fx_geo2} (g, n) VALUES ({shape:odd}, {int:1-100})
w=10   [rows] INSERT INTO {table:fx_geo3} (g, n) VALUES ({point:geo}, {int:1-100})
w=8    [rows] INSERT INTO {table:fx_geo4} (g, n) VALUES ({point}, {int:1-100})
w=3    [rows] UPDATE {table:fx_geo1} SET g = {point} WHERE id = {id}
w=3    [rows] UPDATE {table:fx_geo2} SET g = {shape} WHERE id = {id}
w=2    [rows] UPDATE {table:fx_geo3} SET g = {point:geo} WHERE id = {id}
w=2    [rows] UPDATE {table:fx_geo4} SET g = {point} WHERE id = {id}
w=2    [rows] UPDATE {table:fx_geo1} SET g = ST_GeomFromText(CONCAT('POINT(', ST_X(g) + 1, ' ', ST_Y(g), ')'), 0) WHERE MBRContains({window}, g) LIMIT {int:1-5}
w=2    [rows] UPDATE {table} SET n = n + 1 WHERE id = {id}
w=6    [rows] DELETE FROM {table} WHERE id = {id}
w=1    [rows] DELETE FROM {table:fx_geo2} WHERE MBRWithin(g, {window}) LIMIT {int:1-3}

-- ===== searches (the SPATIAL index is used for MBR* and ST_Contains/Within/Intersects)
w=6    [search] SELECT id FROM {table:fx_geo1} WHERE MBRContains({window}, g)
w=4    [search] SELECT COUNT(*) FROM {table:fx_geo1} WHERE ST_Within(g, {window})
w=6    [search] SELECT id FROM {table:fx_geo2} WHERE MBRIntersects({window}, g)
w=4    [search] SELECT id FROM {table:fx_geo2} WHERE ST_Intersects(g, {window})
w=3    [search] SELECT id FROM {table:fx_geo2} WHERE ST_Contains({window}, g)
w=3    [search] SELECT id FROM {table:fx_geo2} WHERE MBRWithin(g, {window}) ORDER BY id {limit}
w=5    [search] SELECT id FROM {table:fx_geo3} WHERE ST_Within(g, {window:geo})
w=3    [search] SELECT COUNT(*) FROM {table:fx_geo3} WHERE MBRContains({window:geo}, g)
w=3    [search] SELECT id, ST_Distance(g, {point:geo}) AS d FROM {table:fx_geo3} ORDER BY d LIMIT 5
w=3    [search] SELECT id FROM {table:fx_geo4} WHERE MBRContains({window}, g)
w=2    [search] SELECT id, ST_Distance(g, {point}) AS d FROM {table:fx_geo1} ORDER BY d LIMIT 5
w=2    [search] SELECT a.id, b.id FROM {table:fx_geo1} a JOIN fx_geo2 b ON MBRIntersects(a.g, b.g) WHERE a.id = {id} LIMIT 10

-- ===== DDL: rare
w=0.04 [ddl] ALTER TABLE {table:fx_geo4} ADD SPATIAL INDEX sp_x (g)
w=0.04 [ddl] ALTER TABLE {table:fx_geo4} DROP INDEX sp_x
w=0.01 [ddl] ALTER TABLE {table:fx_geo1} DROP INDEX sp_g, ADD SPATIAL INDEX sp_g (g)
w=0.01 [ddl] OPTIMIZE TABLE {table}
w=0.005 [ddl] TRUNCATE TABLE {table}
