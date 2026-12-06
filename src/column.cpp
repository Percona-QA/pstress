/* columns: Column, Blob_Column, Generated_Column and Vector_Column */
#include "random_test_internal.hpp"

/* return column type from a string */
Column::COLUMN_TYPES Column::col_type(std::string type) {
  if (type.compare("INTEGER") == 0)
    return INTEGER;
  else if (type.compare("INT") == 0)
    return INT;
  else if (type.compare("CHAR") == 0)
    return CHAR;
  else if (type.compare("VARCHAR") == 0)
    return VARCHAR;
  else if (type.compare("BOOL") == 0)
    return BOOL;
  else if (type.compare("GENERATED") == 0)
    return GENERATED;
  else if (type.compare("BLOB") == 0)
    return BLOB;
  else if (type.compare("FLOAT") == 0)
    return FLOAT;
  else if (type.compare("DOUBLE") == 0)
    return DOUBLE;
  else if (type.compare("VECTOR") == 0)
    return VECTOR;
  else
    throw std::runtime_error("unhandled " + col_type_to_string(type_) +
                             " at line " + std::to_string(__LINE__));
}

/* return string from a column type */
const std::string Column::col_type_to_string(COLUMN_TYPES type) {
  switch (type) {
  case INTEGER:
    return "INTEGER";
  case INT:
    return "INT";
  case CHAR:
    return "CHAR";
  case DOUBLE:
    return "DOUBLE";
  case FLOAT:
    return "FLOAT";
  case VARCHAR:
    return "VARCHAR";
  case BOOL:
    return "BOOL";
  case BLOB:
    return "BLOB";
  case GENERATED:
    return "GENERATED";
  case VECTOR:
    return "VECTOR";
  case COLUMN_MAX:
    break;
  }
  return "FAIL";
}

/* integer range */

static std::string rand_value_universal(Column::COLUMN_TYPES type_,
                                        int length) {
  int rand_length;
  switch (type_) {
  case (Column::COLUMN_TYPES::INTEGER):
    return std::to_string(
        rand_int(options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt()));
    break;
  case (Column::COLUMN_TYPES::INT):
    return std::to_string(
        rand_int(g_integer_range *
                 options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt()));
    break;
  case (Column::COLUMN_TYPES::FLOAT): {
    return rand_float(options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt());
    break;
  }
  case (Column::COLUMN_TYPES::DOUBLE): {
    return rand_double(1.0 / g_integer_range *
                       options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt());
    break;
  }
  case Column::COLUMN_TYPES::CHAR:
  case Column::COLUMN_TYPES::VARCHAR:
    return "\'" + rand_string(length) + "\'";
    break;
  case Column::COLUMN_TYPES::BOOL:
    return (rand_int(1) == 1 ? "true" : "false");
    break;
  case Column::COLUMN_TYPES::BLOB:
    rand_length = rand_int(length);
    if (rand_int(10) != 10)
      rand_length /= 10;
    return "\'" + rand_string(rand_length) + "\'";
    break;
  case Column::COLUMN_TYPES::GENERATED:
  case Column::COLUMN_TYPES::VECTOR:
  case Column::COLUMN_TYPES::COLUMN_MAX:
    throw std::runtime_error("unhandled " + Column::col_type_to_string(type_) +
                             " at line " + std::to_string(__LINE__));
  }
  return "";
}

/* return random value of  a column*/
std::string Column::rand_value() { return rand_value_universal(type_, length); }

/* return random value of sub string */
std::string Generated_Column::rand_value() {
  return rand_value_universal(g_type, length);
}

/* range of vector components */
static const float g_vector_range = 100;
/* number of vectors in the duplicate pool and of cluster centres */
static const int g_vector_pool_size = 8;
static const int g_vector_clusters = 4;

/* new vector column, random dimension */
Vector_Column::Vector_Column(std::string name, Table *table)
    : Column(name, table, Column::VECTOR) {
  int max_dim = options->at(Option::VECTOR_MAX_DIM)->getInt();
  dim = rand_int(max_dim < 1 ? 1 : max_dim, 1);
  null = true; // NOT NULL, required by the HNSW index
  seed_base = std::hash<std::string>{}(table->name_);
}

/* constructor used by load_metadata */
Vector_Column::Vector_Column(std::string name, Table *table, int dim_)
    : Column(table, Column::VECTOR), dim(dim_) {
  name_ = name;
  seed_base = std::hash<std::string>{}(table->name_);
}

std::vector<float> Vector_Column::rand_vector() const {
  std::uniform_real_distribution<float> dis(-g_vector_range, g_vector_range);
  std::vector<float> values(dim);
  for (auto &v : values)
    v = dis(rng);
  return values;
}

std::vector<float> Vector_Column::seeded_vector(int n) const {
  std::mt19937 gen(static_cast<std::mt19937::result_type>(seed_base + n));
  std::uniform_real_distribution<float> dis(-g_vector_range, g_vector_range);
  std::vector<float> values(dim);
  for (auto &v : values)
    v = dis(gen);
  return values;
}

std::string Vector_Column::to_literal(const std::vector<float> &values) {
  std::ostringstream out;
  out << std::setprecision(6);
  out << (rand_int(9) == 0 ? "TO_VECTOR('[" : "STRING_TO_VECTOR('[");
  for (size_t i = 0; i < values.size(); i++) {
    if (i > 0)
      out << ",";
    out << values[i];
  }
  out << "]')";
  return out.str();
}

bool Vector_Column::parse(const std::string &text,
                          std::vector<float> &values) {
  values.clear();
  auto begin = text.find('[');
  auto end = text.rfind(']');
  if (begin == std::string::npos || end == std::string::npos || end <= begin)
    return false;
  std::stringstream ss(text.substr(begin + 1, end - begin - 1));
  std::string item;
  while (std::getline(ss, item, ',')) {
    char *rest = nullptr;
    float v = std::strtof(item.c_str(), &rest);
    if (rest == item.c_str())
      return false;
    values.push_back(v);
  }
  return values.size() > 0;
}

std::string Vector_Column::literal_with_noise(std::vector<float> values,
                                              float noise) {
  std::uniform_real_distribution<float> dis(-noise, noise);
  for (auto &v : values)
    v += dis(rng);
  return to_literal(values);
}

std::string Vector_Column::uniform_vector_literal() {
  return to_literal(rand_vector());
}

std::string Vector_Column::normal_vector_literal() {
  std::normal_distribution<float> dis(0.0f, g_vector_range / 3.0f);
  std::vector<float> values(dim);
  for (auto &v : values)
    v = dis(rng);
  return to_literal(values);
}

std::string Vector_Column::zero_vector_literal() {
  return to_literal(std::vector<float>(dim, 0));
}

std::string Vector_Column::rand_vector_literal() {
  auto prob = rand_int(99);
  if (prob < 35)
    return uniform_vector_literal();
  if (prob < 50)
    return normal_vector_literal();
  if (prob < 65)
    return to_literal(seeded_vector(rand_int(g_vector_pool_size - 1)));
  if (prob < 68)
    return zero_vector_literal();
  /* cluster: centre plus noise */
  auto values = seeded_vector(g_vector_pool_size +
                              rand_int(g_vector_clusters - 1));
  std::uniform_real_distribution<float> dis(-1, 1);
  for (auto &v : values)
    v += dis(rng);
  return to_literal(values);
}

std::string Vector_Column::rand_value() {
  /* DML always uses the modeled dimension: an index may be dropped before
   * execution, allowing a short vector to be stored. Invalid dimensions are
   * exercised by ANN queries, which cannot leave such rows behind. */
  return rand_vector_literal();
}

/* return table definition */
std::string Column::definition() {
  std::string def = name_ + " " + clause();
  if (null)
    def += " NOT NULL";
  if (auto_increment)
    def += " AUTO_INCREMENT";
  if (compressed) {
    def += " COLUMN_FORMAT COMPRESSED";
  }
  return def;
}

/* add new column, part of create table or Alter table */
Column::Column(std::string name, Table *table, COLUMN_TYPES type)
    : table_(table) {
  type_ = type;
  switch (type) {
  case CHAR:
    name_ = "c" + name;
    length = rand_int(g_max_columns_length, 10);
    break;
  case VARCHAR:
    name_ = "v" + name;
    length = rand_int(g_max_columns_length, 10);
    break;
  case INT:
  case INTEGER:
    name_ = "i" + name;
    if (rand_int(10) == 1)
      length = rand_int(100, 20);
    break;
  case FLOAT:
    name_ = "f" + name;
    break;
  case DOUBLE:
    name_ = "d" + name;
    break;
  case BOOL:
    name_ = "t" + name;
    break;
  case VECTOR:
    name_ = "e" + name;
    break;
  default:
    throw std::runtime_error("unhandled " + col_type_to_string(type_) +
                             " at line " + std::to_string(__LINE__));
  }
}

/* add new blob column, part of create table or Alter table */
Blob_Column::Blob_Column(std::string name, Table *table)
    : Column(table, Column::BLOB) {

  if (options->at(Option::NO_COLUMN_COMPRESSION)->getBool() == false &&
      rand_int(1) == 1)
    compressed = true;
  switch (rand_int(5, 1)) {
  case 1:
    sub_type = "MEDIUMTEXT";
    name_ = "mt" + name;
    break;
  case 2:
    sub_type = "TEXT";
    name_ = "t" + name;
    break;
  case 3:
    sub_type = "LONGTEXT";
    name_ = "lt" + name;
    break;
  case 4:
    sub_type = "BLOB";
    name_ = "b" + name;
    break;
  case 5:
    sub_type = "LONGBLOB";
    name_ = "lb" + name;
    break;
  }
}

Blob_Column::Blob_Column(std::string name, Table *table, std::string sub_type_)
    : Column(table, Column::BLOB) {
  name_ = name;
  sub_type = sub_type_;
}

/* Constructor used for load metadata */
Generated_Column::Generated_Column(std::string name, Table *table,
                                   std::string clause, std::string sub_type)
    : Column(table, Column::GENERATED) {
  name_ = name;
  str = clause;
  g_type = Column::col_type(sub_type);
}

bool Generated_Column::has_base_column(const Table *table) {
  for (auto col : *table->columns_) {
    if (!col->auto_increment && col->type_ != GENERATED && col->type_ != VECTOR)
      return true;
  }
  return false;
}

/* Generated column constructor. lock table before calling */
Generated_Column::Generated_Column(std::string name, Table *table)
    : Column(table, Column::GENERATED) {
  name_ = "g" + name;
  auto blob_supported = !options->at(Option::NO_BLOB)->getBool();
  g_type = COLUMN_MAX;
  /* Generated columns are 2:2:2:2 (INT:VARCHAR:CHAR:BLOB) */
  while (g_type == COLUMN_MAX) {
    auto x = rand_int(4, 1);
    if (x <= 1)
      g_type = INT;
    else if (x <= 2)
      g_type = VARCHAR;
    else if (x <= 3)
      g_type = CHAR;
    else if (blob_supported && x <= 4) {
      g_type = BLOB;
    }
  }

  if (options->at(Option::NO_COLUMN_COMPRESSION)->getBool() == false &&
      rand_int(1) == 1 && g_type == BLOB)
    compressed = true;

  /*number of columns in generated columns */
  size_t columns = rand_int(.6 * table->columns_->size()) + 1;

  std::vector<size_t> col_pos; // position of columns
  while (col_pos.size() < columns) {
    size_t col = rand_int(table->columns_->size() - 1);
    if (!table->columns_->at(col)->auto_increment &&
        table->columns_->at(col)->type_ != GENERATED &&
        table->columns_->at(col)->type_ != VECTOR)
      col_pos.push_back(col);
  }

  if (g_type == INT || g_type == INTEGER) {
    str = " " + col_type_to_string(g_type) + " GENERATED ALWAYS AS (";
    for (auto pos : col_pos) {
      auto col = table->columns_->at(pos);
      if (col->type_ == VARCHAR || col->type_ == CHAR || col->type_ == BLOB)
        str += " LENGTH(" + col->name_ + ")+";
      else if (col->type_ == INT || col->type_ == INTEGER ||
               col->type_ == BOOL || col->type_ == FLOAT ||
               col->type_ == DOUBLE)
        str += " " + col->name_ + "+";
      else
        throw std::runtime_error("unhandled " + col_type_to_string(col->type_) +
                                 " at line " + std::to_string(__LINE__));
    }
    str.pop_back();
  } else if (g_type == VARCHAR || g_type == CHAR || g_type == BLOB) {
    auto size = rand_int(g_max_columns_length, col_pos.size());
    int actual_size = 0;
    std::string gen_sql;
    for (auto pos : col_pos) {
      auto col = table->columns_->at(pos);
      auto current_size = rand_int((int)size / col_pos.size() * 2, 1);
      int column_size = 0;
      /* base column */
      switch (col->type_) {
      case INT:
      case INTEGER:
        column_size = 10; // interger max string size is 10
        break;
      case FLOAT:
      case DOUBLE:
        column_size = 10;
        break;
      case BOOL:
        column_size = 1;
        break;
      case VARCHAR:
      case CHAR:
        column_size = col->length;
        break;
      case BLOB:
        column_size = 5000; // todo set it different subtype
        break;
      case COLUMN_MAX:
      case GENERATED:
      case VECTOR:
        throw std::runtime_error("unhandled " + col_type_to_string(col->type_) +
                                 " at line " + std::to_string(__LINE__));
      }
      if (column_size > current_size) {
        actual_size += current_size;
        gen_sql += "SUBSTRING(" + col->name_ + ",1," +
                   std::to_string(current_size) + "),";
      } else {
        actual_size += column_size;
        gen_sql += col->name_ + ",";
      }
    }
    gen_sql.pop_back();
    str = " " + col_type_to_string(g_type);
    if (g_type == VARCHAR || g_type == CHAR)
      str += "(" + std::to_string(actual_size) + ")";
    str += " GENERATED ALWAYS AS (CONCAT(";
    str += gen_sql;
    str += ")";
    length = actual_size;
  } else {
    throw std::runtime_error("unhandled " + col_type_to_string(g_type) +
                             " at line " + std::to_string(__LINE__));
  }
  str += ")";

  if (rand_int(2) == 1 || compressed)
    str += " STORED";
}
