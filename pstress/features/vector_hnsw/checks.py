"""Result checks for the vector_hnsw feature: on its own tables (fx_vec...)
and on pstress's vector tables (tt_N_v, through pstress's own HNSW index).
The checks themselves are in hnsw_checks.py."""

from pstress_ext.feature import check
from vector_hnsw import hnsw_checks


@check(every=10)
def index_equals_exact_scan(ctx):
    hnsw_checks.index_equals_exact_scan(ctx, ctx.tables() + ctx.pstress_tables())


@check(every=10)
def row_finds_itself(ctx):
    hnsw_checks.row_finds_itself(ctx, ctx.tables() + ctx.pstress_tables())


@check(every=10)
def index_returns_all_rows(ctx):
    """PS-11828: the index must return every row at ef_search 100000."""
    hnsw_checks.index_returns_all_rows(ctx, ctx.tables() + ctx.pstress_tables())
