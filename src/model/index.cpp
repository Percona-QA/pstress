/* indexes: Index and Ind_col */
#include "random_test_internal.hpp"

Index::~Index() {
  for (auto id_col : *columns_) {
    delete id_col;
  }
  delete columns_;
}

Ind_col::Ind_col(Column *c, bool d) : column(c), desc(d) {}

Index::Index(std::string n) : name_(n), columns_() {
  columns_ = new std::vector<Ind_col *>;
}

void Index::AddInternalColumn(Ind_col *column) { columns_->push_back(column); }

const std::string Index::kind_to_string(KIND kind) {
  switch (kind) {
  case REGULAR:
    return "REGULAR";
  case HNSW:
    return "HNSW";
  }
  return "FAIL";
}

Index::KIND Index::string_to_kind(const std::string &str) {
  if (str.compare("REGULAR") == 0)
    return REGULAR;
  if (str.compare("HNSW") == 0)
    return HNSW;
  throw std::runtime_error("unhandled index kind " + str);
}

std::string Index::hnsw_type_clause() {
  std::string def = rand_int(1) == 0 ? " TYPE " : " USING ";
  def += rand_int(3) == 0 ? "HNSW" : "hnsw";
  std::vector<std::string> opts;
  if (m > 0)
    opts.push_back("M = " + std::to_string(m));
  if (!metric.empty())
    opts.push_back("metric = " + metric);
  if (opts.size() == 2 && rand_int(1) == 0)
    std::swap(opts[0], opts[1]);
  if (!opts.empty()) {
    def += " (";
    for (size_t i = 0; i < opts.size(); i++)
      def += (i > 0 ? ", " : "") + opts[i];
    def += ")";
  }
  return def;
}

/* index definition */
std::string Index::definition() {
  std::string def;
  if (kind == HNSW) {
    /* VECTOR KEY|INDEX name (col) TYPE|USING hnsw [(M = m, metric = x)] */
    def += rand_int(1) == 0 ? "VECTOR KEY " : "VECTOR INDEX ";
    def += name_ + " (" + columns_->at(0)->column->name_ + ")";
    def += hnsw_type_clause() + " ";
    return def;
  }
  def += "INDEX " + name_ + "(";
  for (auto idc : *columns_) {
    def += idc->column->name_;

    /* blob columns should have prefix length */
    if (idc->column->type_ == Column::BLOB ||
        (idc->column->type_ == Column::GENERATED &&
         static_cast<Generated_Column *>(idc->column)->generate_type() ==
             Column::BLOB))
      def += "(" + std::to_string(rand_int(g_max_columns_length, 1)) + ")";

    def += (idc->desc ? " DESC" : (rand_int(3) ? "" : " ASC"));
    def += ", ";
  }
  def.erase(def.length() - 2);
  def += ") ";
  return def;
}
