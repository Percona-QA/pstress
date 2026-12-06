/* table model: creation of random tables, their columns and indexes, and
 * table definitions */
#include "random_test_internal.hpp"

/* pick some algorithm. and if caller pass value of algo & lock set it */
inline static std::string
pick_algorithm_lock(std::string *const algo = nullptr,
                    std::string *const lock = nullptr) {

  std::string current_lock;
  std::string current_algo;

  current_algo = algorithms[rand_int(algorithms.size() - 1)];

/*
  Support Matrix	LOCK=DEFAULT	LOCK=EXCLUSIVE	 LOCK=NONE      LOCK=SHARED
  ALGORITHM=INPLACE	Supported	Supported	 Supported      Supported
  ALGORITHM=COPY	Supported	Supported	 Not Supported  Supported
  ALGORITHM=INSTANT	Supported	Not Supported	 Not Supported  Not Supported
  ALGORITHM=DEFAULT	Supported	Supported        Supported      Supported
*/

  /* If current_algo=INSTANT, we can set current_lock=DEFAULT directly as it is
   * the only supported option */
  if (current_algo == "INSTANT")
    current_lock = "DEFAULT";
  /* If current_algo=COPY; MySQL supported LOCK values are
   * DEFAULT,EXCLUSIVE,SHARED. At this point, it may pick LOCK=NONE as well, but
   * we will handle it later in the code. If current_algo=INPLACE|DEFAULT;
   * randomly pick any value, since all lock types are supported.*/
  else
    current_lock = locks[rand_int(locks.size() - 1)];

  /* Handling the incompatible combination at the end.
   * A user may see a deviation if he has opted for --alter-lock to NOT
   * run with DEFAULT. But this is an exceptional case.
   */
  if (current_algo == "COPY" && current_lock == "NONE")
    current_lock = "DEFAULT";

  if (algo != nullptr)
    *algo = current_algo;
  if (lock != nullptr)
    *lock = current_lock;

  return " LOCK=" + current_lock + ", ALGORITHM=" + current_algo;
}

/* prepare single quoted string for LIKE clause */
std::string &Table::prepare_like_string(std::string &&str) {
  /* Check if the incoming string is empty */
  if (str.at(0) == '\'' && str.at(1) == '\'')
    str = str.insert(1, 1, '%');
  /* Processing the single quoted values that are returned by 'rand_string' */
  else if (str.at(0) == '\'') {
    str = str.substr(0, 2);
    str = str.insert(2, 1, '\'');
    str = str.insert(1, 1, '%');
    str = str.insert(3, 1, '%');
  } else /*Return non-string number with single quotes */ {
    str = "\'%" + str + "%\'";
  }
  return str;
}

Table::Table(std::string n) : name_(n), indexes_() {
  columns_ = new std::vector<Column *>;
  indexes_ = new std::vector<Index *>;
}

/* Constructor used by load_metadata */
Partition::Partition(std::string n, std::string part_type_, int number_of_part_)
    : Table(n), number_of_part(number_of_part_) {
  set_part_type(part_type_);
}

/* Constructor used by new Partiton table */
Partition::Partition(std::string n) : Table(n) {

  part_type = supported[rand_int(supported.size() - 1)];

  number_of_part = rand_int(options->at(Option::MAX_PARTITIONS)->getInt(), 2);

  /* randomly pick ranges for partition */
  if (part_type == RANGE) {
    auto number_of_records =
        options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt();
    for (int i = 0; i < number_of_part; i++) {
      positions.emplace_back("p",
                             rand_int(g_integer_range * number_of_records));
    }
    std::sort(positions.begin(), positions.end(), Partition::compareRange);
    for (int i = 0; i < number_of_part; i++) {
      positions.at(i).name = "p" + std::to_string(i);
    }
    // adjust the range so we don't have overlapping ranges
    for (int i = 1; i < number_of_part; i++) {
      if (positions.at(i).range == positions.at(i - 1).range)
        for (int j = i; j < number_of_part; j++)
          positions.at(j).range++;
    }

  } else if (part_type == LIST) {
    auto number_of_records =
        rand_int(maximum_records_in_each_parititon_list * number_of_part,
                 number_of_part);

    /* temporary vector to store all number_of_records */
    for (int i = 0; i < number_of_records; i++)
      total_left_list.push_back(i);

    for (int i = 0; i < number_of_part; i++) {
      lists.emplace_back("p" + std::to_string(i));
      auto number_of_records_in_partition =
          rand_int(number_of_records) / number_of_part;

      if (number_of_records_in_partition == 0)
        number_of_records_in_partition = 1;

      for (int j = 0; j < number_of_records_in_partition; j++) {
        auto curr = rand_int(total_left_list.size() - 1);
        lists.at(i).list.push_back(total_left_list.at(curr));
        total_left_list.erase(total_left_list.begin() + curr);
      }
    }
  }
}

Table::~Table() {
  for (auto ind : *indexes_)
    delete ind;
  for (auto col : *columns_) {
    col->mutex.lock();
    delete col;
  }
  delete columns_;
  delete indexes_;
}

/* create default column */
void Table::CreateDefaultColumn() {
  if (type == FK) {
    std::string name = "fk_col";
    Column::COLUMN_TYPES type = Column::INTEGER;
    AddInternalColumn(new Column{name, this, type});
  }

  /* if table is partition add new column */
  if (type == PARTITION) {
    std::string name = "p_col";
    Column::COLUMN_TYPES type;
    if (static_cast<Partition *>(this)->part_type == Partition::LIST)
      type = Column::INTEGER;
    else
      type = Column::INT;
    auto col = new Column{name, this, type};
    AddInternalColumn(col);
  }

  CreateRandomColumns(true, false);
}

/* add random columns */
void Table::CreateRandomColumns(bool pk_allowed, bool has_auto_increment) {
  auto no_auto_inc = opt_bool(NO_AUTO_INC);

  /* create normal column */
  static auto max_col = opt_int(COLUMNS);

  auto max_columns = rand_int(max_col, 1);

  for (int i = 0; i < max_columns; i++) {
    std::string name;
    Column::COLUMN_TYPES type;
    Column *col;
    /*  if we need to create primary column */

    /* First column can be primary */
    if (pk_allowed && i == 0 &&
        rand_int(100) <= options->at(Option::PRIMARY_KEY)->getInt()) {
      type = Column::INT;
      name = "pkey";
      col = new Column{name, this, type};
      col->primary_key = true;

      if (!no_auto_inc && rand_int(3) < 3) {
        /* 75% of primary key tables are autoinc */
        if (this->type == PARTITION && rand_int(3) == 1)
          columns_->at(0)->auto_increment = true;
        else
          col->auto_increment = true;
        has_auto_increment = true;
      }
    } else {
      name = std::to_string(i);
      Column::COLUMN_TYPES col_type = Column::COLUMN_MAX;
      static auto no_virtual_col = opt_bool(NO_VIRTUAL_COLUMNS);
      static auto no_blob_col = opt_bool(NO_BLOB);

      /* loop untill we select some column */
      while (col_type == Column::COLUMN_MAX) {

        /* columns are 6:2:2:4:2:2:1 INT:FLOAT:DOUBLE:VARCHAR:CHAR:BLOB:BOOL */
        auto prob = rand_int(19);

        /* intial columns can't be generated columns. also 50% of tables last
         * columns are virtuals */
        if (!no_virtual_col && i >= .8 * max_columns && rand_int(1) == 1 &&
            Generated_Column::has_base_column(this))
          col_type = Column::GENERATED;
        else if (prob < 5)
          col_type = Column::INT;
        else if (prob < 6)
          col_type = Column::INTEGER;
        else if (prob < 8)
          col_type = Column::FLOAT;
        else if (prob < 10)
          col_type = Column::DOUBLE;
        else if (prob < 14)
          col_type = Column::VARCHAR;
        else if (prob < 16)
          col_type = Column::CHAR;
        else if (!no_blob_col && prob < 18)
          col_type = Column::BLOB;
        else if (prob == 19)
          col_type = Column::BOOL;
      }

      if (col_type == Column::GENERATED)
        col = new Generated_Column(name, this);
      else if (col_type == Column::BLOB)
        col = new Blob_Column(name, this);
      else
        col = new Column(name, this, col_type);

      /* 25% column can have auto_inc */
      if (col->type_ == Column::INT && !no_auto_inc &&
          has_auto_increment == false && rand_int(100) > 25) {
        col->auto_increment = true;
        has_auto_increment = true;
      }
    }
    AddInternalColumn(col);
  }
}

/* create default indexes */
void Table::CreateDefaultIndex() {

  int auto_inc_pos = -1; // auto_inc_column_position

  static size_t max_indexes = opt_int(INDEXES);

  if (max_indexes == 0)
    return;

  /* if table have few column, decrease number of indexes */
  size_t indexes = rand_int(
      columns_->size() < max_indexes ? columns_->size() : max_indexes, 1);

  /* for auto-inc columns handling, we need to add auto_inc as first column */
  for (size_t i = 0; i < columns_->size(); i++) {
    if (columns_->at(i)->auto_increment) {
      auto_inc_pos = i;
    }
  }

  /*which column will have auto_inc */
  auto_inc_index = rand_int(indexes - 1, 0);

  for (size_t i = 0; i < indexes; i++) {
    Index *id = new Index(name_ + "i" + std::to_string(i));

    static size_t max_columns = opt_int(INDEX_COLUMNS);

    /* compressed and vector columns can't be in a regular index */
    int number_of_compressed = 0;

    for (auto column : *columns_)
      if (column->compressed || column->type_ == Column::VECTOR)
        number_of_compressed++;

    size_t number_of_columns = columns_->size() - number_of_compressed;

    /* only compressed or vector columns */
    if (number_of_columns == 0)
      return;

    number_of_columns = rand_int(
        (max_columns < number_of_columns ? max_columns : number_of_columns), 1);

    std::vector<int> col_pos; // position of columns

    /* pick some columns */
    while (col_pos.size() < number_of_columns) {
      int current = rand_int(columns_->size() - 1);
      if (columns_->at(current)->compressed ||
          columns_->at(current)->type_ == Column::VECTOR)
        continue;
      /* auto-inc column should be first column in auto_inc_index */
      if (auto_inc_pos != -1 && i == auto_inc_index && col_pos.size() == 0)
        col_pos.push_back(auto_inc_pos);
      else {
        bool already_added = false;
        for (auto id : col_pos) {
          if (id == current)
            already_added = true;
        }
        if (!already_added)
          col_pos.push_back(current);
      }
    } // while

    for (auto pos : col_pos) {
      auto col = columns_->at(pos);
      static bool no_desc_support = opt_bool(NO_DESC_INDEX);
      bool column_desc = false;
      if (!no_desc_support) {
        column_desc = rand_int(100) < DESC_INDEXES_IN_COLUMN
                          ? true
                          : false; // 33 % are desc //
      }
      id->AddInternalColumn(
          new Ind_col(col, column_desc)); // desc is set as true
    }
    AddInternalIndex(id);
  }
}

/* primary key, vector column, then the usual random columns */
void Vector_table::CreateDefaultColumn() {
  auto no_auto_inc = opt_bool(NO_AUTO_INC);

  auto pk = new Column{"pkey", this, Column::INT};
  pk->primary_key = true;
  pk->unsigned_big = true;
  pk->length = 0;
  if (!no_auto_inc && rand_int(3) < 3)
    pk->auto_increment = true;
  AddInternalColumn(pk);

  AddInternalColumn(new Vector_Column("vec", this));

  CreateRandomColumns(false, pk->auto_increment);
}

/* the usual regular indexes plus the HNSW index */
void Vector_table::CreateDefaultIndex() {
  Table::CreateDefaultIndex();

  /* the regular index creation can stop early, the auto_inc index must then
   * not point to the HNSW index */
  if (auto_inc_index >= indexes_->size())
    auto_inc_index = std::numeric_limits<size_t>::max();

  auto index = new_hnsw_index(name_ + "hnsw");
  if (index != nullptr)
    AddInternalIndex(index);
}

Column *Vector_table::pk_column() const {
  for (auto col : *columns_) {
    if (col->primary_key)
      return col;
  }
  return nullptr;
}

Vector_Column *Vector_table::vector_column() const {
  for (auto col : *columns_) {
    if (col->type_ == Column::VECTOR)
      return static_cast<Vector_Column *>(col);
  }
  return nullptr;
}

Index *Vector_table::new_hnsw_index(const std::string &name) const {
  auto col = vector_column();
  if (col == nullptr)
    return nullptr;
  auto index = new Index(name);
  index->kind = Index::HNSW;
  index->AddInternalColumn(new Ind_col(col, false));
  /* 30% use the server default M */
  auto prob = rand_int(99);
  if (prob < 30)
    index->m = 0;
  else if (prob < 35)
    index->m = rand_int(200, 2);
  else
    index->m = rand_int(32, 2);
  if (rand_int(2) == 0)
    index->metric = "euclidean";
  return index;
}

bool Vector_table::can_drop_column(const Column *col) const {
  return !col->primary_key && col->type_ != Column::VECTOR;
}

bool Vector_table::can_modify_column(const Column *col) const {
  return !col->primary_key;
}

std::string Table::algorithm_lock(std::string *const algo,
                                  std::string *const lock) {
  return pick_algorithm_lock(algo, lock);
}

std::string Vector_table::algorithm_lock(std::string *const algo,
                                         std::string *const lock) {
  /* legal again once the HNSW index has been dropped */
  if (hnsw_index() != nullptr)
    return hnsw_algorithm_lock(algo, lock);
  return pick_algorithm_lock(algo, lock);
}

std::string Vector_table::hnsw_algorithm_lock(std::string *const algo,
                                              std::string *const lock) {
  std::string current_algo;
  std::string current_lock;
  pick_algorithm_lock(&current_algo, &current_lock);

  if (current_algo == "INSTANT")
    current_algo = rand_int(1) == 0 ? "INPLACE" : "DEFAULT";
  if (current_lock == "NONE")
    current_lock = rand_int(1) == 0 ? "SHARED" : "DEFAULT";

  if (algo != nullptr)
    *algo = current_algo;
  if (lock != nullptr)
    *lock = current_lock;

  return " LOCK=" + current_lock + ", ALGORITHM=" + current_algo;
}

Vector_table *pick_vector_table() {
  if (!vector_enabled())
    return nullptr;

  int count = 0;
  for (auto table : *all_tables)
    if (table->type == Table::VECTOR)
      ++count;
  if (count == 0)
    return nullptr;

  /* One random draw preserves uniform selection and the run's RNG sequence. */
  int selected = rand_int(count - 1);
  for (auto table : *all_tables)
    if (table->type == Table::VECTOR && selected-- == 0)
      return static_cast<Vector_table *>(table);
  return nullptr;
}

/* Create new table and pick some attributes */
Table *Table::table_id(TABLE_TYPES type, int id) {
  Table *table;
  std::string name = TABLE_PREFIX + std::to_string(id);
  switch (type) {
  case PARTITION:
    table = new Partition(name + PARTITION_SUFFIX);
    break;
  case NORMAL:
    table = new Table(name);
    break;
  case TEMPORARY:
    table = new Temporary_table(name + TEMP_SUFFIX);
    break;
  default:
    throw std::runtime_error("Unhandle Table type");
  case FK:
    table = new FK_table(name + FK_SUFFIX);
    break;
  case VECTOR:
    table = new Vector_table(name + VECTOR_SUFFIX);
    break;
  }

  table->type = type;

  table->number_of_initial_records =
      options->at(Option::EXACT_INITIAL_RECORDS)->getBool()
          ? options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt()
          : rand_int(options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt());
  static auto no_encryption = opt_bool(NO_ENCRYPTION);

  /* temporary table on 8.0 can't have key block size */
  if (!(server_version() >= 80000 && type == TEMPORARY)) {
    if (g_key_block_size.size() > 0)
      table->key_block_size =
          g_key_block_size[rand_int(g_key_block_size.size() - 1)];

    if (table->key_block_size > 0 && rand_int(2) == 0) {
      table->row_format = "COMPRESSED";
    }

    if (table->key_block_size == 0 && g_row_format.size() > 0)
      table->row_format = g_row_format[rand_int(g_row_format.size() - 1)];
  }

  /* with more number of tablespace there are more chances to have table in
   * tablespaces */
  static int tbs_count = opt_int(NUMBER_OF_GENERAL_TABLESPACE);

  /* partition and temporary tables don't have tablespaces */
  if (table->type == PARTITION && !no_encryption) {
    table->encryption = g_encryption[rand_int(g_encryption.size() - 1)];
  } else if (table->type != TEMPORARY && !no_encryption) {
    int rand_index = rand_int(g_encryption.size() - 1);
    if (g_encryption.at(rand_index) == "Y" ||
        g_encryption.at(rand_index) == "N") {
      if (g_tablespace.size() > 0 && rand_int(tbs_count) != 0) {
        table->tablespace = g_tablespace[rand_int(g_tablespace.size() - 1)];
        if (table->tablespace.substr(table->tablespace.size() - 2, 2)
                .compare("_e") == 0)
          table->encryption = "Y";
        table->row_format.clear();
        if (g_innodb_page_size > INNODB_16K_PAGE_SIZE ||
            table->tablespace.compare("innodb_system") == 0 ||
            stoi(table->tablespace.substr(3, 2)) == g_innodb_page_size)
          table->key_block_size = 0;
        else
          table->key_block_size = std::stoi(table->tablespace.substr(3, 2));
      }
    } else
      table->encryption = g_encryption.at(rand_index);
  }

  if (encrypted_temp_tables && table->type == TEMPORARY)
    table->encryption = 'Y';

  if (encrypted_sys_tablelspaces &&
      table->tablespace.compare("innodb_system") == 0) {
    table->encryption = 'Y';
  }

  /* 25 % tables are compress */
  if (table->type != TEMPORARY && table->tablespace.empty() and
      rand_int(3) == 1 && g_compression.size() > 0) {
    table->compression = g_compression[rand_int(g_compression.size() - 1)];
    table->row_format.clear();
    table->key_block_size = 0;
  }

  /* with a vector index every later ALTER that keeps an explicit
   * KEY_BLOCK_SIZE is refused, so vector tables have none. That also rules
   * out the compressed general tablespaces. key_block_size > 0 is what set
   * ROW_FORMAT=COMPRESSED above, so clear that too */
  if (type == VECTOR && table->key_block_size > 0) {
    table->key_block_size = 0;
    table->tablespace.clear();
    table->row_format.clear();
  }

  static auto engine = options->at(Option::ENGINE)->getString();
  table->engine = engine;

  /* If indexes are disabled, also disable auto_inc */
  if (!options->at(Option::INDEXES)->getInt())
    options->at(Option::NO_AUTO_INC)->setBool(true);

  table->CreateDefaultColumn();
  table->CreateDefaultIndex();
  if (type == FK) {
    static_cast<FK_table *>(table)->pickRefrence(table);
  }

  return table;
}

/* check if table has a primary key */
bool Table::has_pk() const {
  for (const auto &col : *columns_) {
    if (col->primary_key)
      return true;
  }
  return false;
}

Index *Table::hnsw_index() const {
  for (auto index : *indexes_) {
    if (index->kind == Index::HNSW)
      return index;
  }
  return nullptr;
}

/* prepare table definition */
std::string Table::definition(bool with_index) {
  std::string def = "CREATE";
  if (type == TEMPORARY)
    def += " TEMPORARY";
  def += " TABLE " + name_ + " (";

  if (columns_->size() == 0)
    throw std::runtime_error("no column in table " + name_);

  /* add columns */
  for (auto col : *columns_) {
    def += col->definition() + ", ";
  }

  /* if column has primary key */
  for (auto col : *columns_) {
    if (col->primary_key) {
      def += " PRIMARY KEY(";
      if (type == PARTITION) {
        if (rand_int(1) == 0)
          def += col->name_ + ", ip_col";
        else
          def += "ip_col, " + col->name_;
      } else
        def += col->name_;
      def += +"), ";
    }
  }

  if (with_index) {
    if (indexes_->size() > 0) {
      for (auto id : *indexes_) {
        def += id->definition() + ", ";
      }
      if (type == FK) {
        auto fk = static_cast<FK_table *>(this);
        def += " FOREIGN KEY (ifk_col) REFERENCES " + fk->parent->name_ +
               " (ipkey) ";
        def += " ON UPDATE " + fk->enumToString(fk->on_update) + " ON DELETE " +
            fk->enumToString(fk->on_delete);
        def += ", ";
      }
    }

  } else {
    /* only load autoinc */
    if (auto_inc_index < indexes_->size()) {
      def += indexes_->at(auto_inc_index)->definition() + ", ";
    }
  }

  def.erase(def.length() - 2);

  def += " )";
  static auto no_encryption = opt_bool(NO_ENCRYPTION);
  bool keyring_key_encrypt_flag = 0;

  if (!no_encryption && type != TEMPORARY) {
    if (encryption == "Y" || encryption == "N")
      def += " ENCRYPTION='" + encryption + "'";
    else if (encryption == "KEYRING") {
      keyring_key_encrypt_flag = 1;
      switch (rand_int(2)) {
      case 0:
        def += "ENCRYPTION='KEYRING'";
        break;
      case 1:
        def += " ENCRYPTION_KEY_ID=" + std::to_string(rand_int(9));
        break;
      case 2:
        def += " ENCRYPTION='KEYRING' ENCRYPTION_KEY_ID=" +
               std::to_string(rand_int(9));
        break;
      }
    }
  }

  if (!compression.empty())
    def += " COMPRESSION='" + compression + "'";

  if (!tablespace.empty() && !keyring_key_encrypt_flag)
    def += " TABLESPACE=" + tablespace;

  if (key_block_size > 1)
    def += " KEY_BLOCK_SIZE=" + std::to_string(key_block_size);

  if (row_format.size() > 0)
    def += " ROW_FORMAT=" + row_format;

  if (!engine.empty())
    def += " ENGINE=" + engine;

  if (type == PARTITION) {
    auto par = static_cast<Partition *>(this);
    def += " PARTITION BY " + par->get_part_type() + " (ip_col)";
    switch (par->part_type) {
    case Partition::HASH:
    case Partition::KEY:
      def += " PARTITIONS " + std::to_string(par->number_of_part);
      break;
    case Partition::RANGE:
      def += "(";
      for (size_t i = 0; i < par->positions.size(); i++) {
        std::string range;
        if (i == par->positions.size() - 1)
          range = "MAXVALUE";
        else
          range = std::to_string(par->positions[i].range);

        def += " PARTITION p" + std::to_string(i) + " VALUES LESS THAN (" +
               range + ")";

        if (i == par->positions.size() - 1)
          def += ")";
        else
          def += ",";
      }
      break;
    case Partition::LIST:
      def += "(";
      for (size_t i = 0; i < par->lists.size(); i++) {
        def += " PARTITION " + par->lists.at(i).name + " VALUES IN (";
        auto list = par->lists.at(i).list;
        for (size_t j = 0; j < list.size(); j++) {
          def += std::to_string(list.at(j));
          if (j == list.size() - 1)
            def += ")";
          else
            def += ",";
        }
        if (i == par->lists.size() - 1)
          def += ")";
        else
          def += ",";
      }
      break;
    }
  }
  return def;
}

/* create default table includes all tables*/
void generate_metadata_for_tables() {
  auto tables = opt_int(TABLES);

  auto only_temporary_tables = opt_bool(ONLY_TEMPORARY);

  if (!only_temporary_tables) {
    for (int i = 1; i <= tables; i++) {
      if (!options->at(Option::ONLY_PARTITION)->getBool()) {
        auto parent_table = Table::table_id(Table::NORMAL, i);
        all_tables->push_back(parent_table);

        /* Create FK table */
        if (!options->at(Option::NO_FK)->getBool() &&
            options->at(Option::FK_PROB)->getInt() > rand_int(100) &&
            parent_table->has_pk()) {
          auto child_table = Table::table_id(Table::FK, i);
          all_tables->push_back(child_table);
          static_cast<FK_table *>(child_table)->parent = parent_table;
        }
      }

      if (!options->at(Option::NO_PARTITION)->getBool() &&
          options->at(Option::PARTITION_PROB)->getInt() > rand_int(100))
        all_tables->push_back(Table::table_id(Table::PARTITION, i));

      /* vector_enabled() first, so the random sequence of a run without
       * vector support does not change */
      if (vector_enabled() &&
          options->at(Option::VECTOR_PROB)->getInt() > rand_int(99))
        all_tables->push_back(Table::table_id(Table::VECTOR, i));
      /*
      if (!options->at(Option::NO_FK)->getBool() &&
          options->at(Option::FK_PROB)->getInt() > rand_int(100))
        all_tables->push_back(Table::table_id(Table::FK, i));
        */
    }
  }
}
