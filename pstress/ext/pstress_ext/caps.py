"""Server capabilities a feature can ask for with `requires:` in feature.yaml.

Each probe is one or more statements that must all succeed (a SELECT must
also return a row). To add one, add an entry here; features then just name it.
Probes run every trial and must not depend on optional parts of the server
(performance_schema can be off): test the capability itself where possible.
"""

from .db import StatementError

PROBES = {
    "hnsw": [
        "SELECT @@innodb_hnsw_ef_search",
        "SELECT DISTANCE(STRING_TO_VECTOR('[1]'), STRING_TO_VECTOR('[1]'), 'euclidean')",
    ],
    # an encrypted table can be created only with a working keyring (else 3185)
    "keyring": [
        "DROP TABLE IF EXISTS pstress_ext_keyring_probe",
        "CREATE TABLE pstress_ext_keyring_probe (i INT) ENCRYPTION='Y'",
        "DROP TABLE pstress_ext_keyring_probe",
    ],
    "ngram": [
        "SELECT 1 FROM information_schema.plugins "
        "WHERE plugin_name = 'ngram' AND plugin_status = 'ACTIVE' HAVING COUNT(*) = 1",
    ],
}


def missing(db, requires):
    """Return the names in `requires` the server does not support."""
    absent = []
    for name in requires:
        if name not in PROBES:
            raise ValueError(f"unknown capability '{name}' (known: {sorted(PROBES)})")
        try:
            for sql in PROBES[name]:
                rows = db.run(sql, "caps")
                if not rows and sql.lstrip().upper().startswith("SELECT"):
                    raise StatementError(0, "no rows")
        except StatementError:
            absent.append(name)
    return absent


def missing_sql(db, statements):
    """Return the statements of a feature's requires_sql that fail or return no rows."""
    absent = []
    for sql in statements:
        try:
            if not db.run(sql, "caps"):
                absent.append(sql)
        except StatementError:
            absent.append(sql)
    return absent
