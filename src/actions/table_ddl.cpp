/* table DDL actions */
#include "random_test_internal.hpp"

void Table::DropCreate(Thd1 *thd) {
  std::unique_lock<std::shared_mutex> schema_lock(vector_schema_mutex,
                                                  std::defer_lock);
  if (type == VECTOR && !schema_lock.try_lock())
    return;

  execute_sql("DROP TABLE " + name_, thd);
  std::string def = definition();
  if (!execute_sql(def, thd) && tablespace.size() > 0) {
    std::string tbs = " TABLESPACE=" + tablespace + "_rename";

    auto no_encryption = opt_bool(NO_ENCRYPTION);

    std::string encrypt_sql = " ENCRYPTION = " + encryption;

    /* If tablespace is rename or encrypted, or tablespace rename/encrypted */
    if (!execute_sql(def + tbs, thd))
      if (!no_encryption && (execute_sql(def + encrypt_sql, thd) ||
                             execute_sql(def + encrypt_sql + tbs, thd))) {
        table_mutex.lock();
        if (encryption.compare("Y") == 0)
          encryption = 'N';
        else if (encryption.compare("N") == 0)
          encryption = 'Y';
        table_mutex.unlock();
      }
  }
}

void Table::Optimize(Thd1 *thd) {
  if (type == PARTITION && rand_int(4) == 1) {
    table_mutex.lock();
    int partition =
        rand_int(static_cast<Partition *>(this)->number_of_part - 1);
    table_mutex.unlock();
    execute_sql("ALTER TABLE " + name_ + " OPTIMIZE PARTITION p" +
                    std::to_string(partition),
                thd);
  } else
    execute_sql("OPTIMIZE TABLE " + name_, thd);
}

void Table::Check(Thd1 *thd) {
  if (type == PARTITION && rand_int(4) == 1) {
    table_mutex.lock();
    int partition =
        rand_int(static_cast<Partition *>(this)->number_of_part - 1);
    table_mutex.unlock();
    get_check_result("ALTER TABLE " + name_ + " CHECK PARTITION p" +
                         std::to_string(partition),
                     thd);
  } else
    get_check_result("CHECK TABLE " + name_, thd);
}

void Table::Analyze(Thd1 *thd) {
  if (type == PARTITION && rand_int(4) == 1) {
    table_mutex.lock();
    int partition =
        rand_int(static_cast<Partition *>(this)->number_of_part - 1);
    table_mutex.unlock();
    execute_sql("ALTER TABLE " + name_ + " ANALYZE PARTITION p" +
                    std::to_string(partition),
                thd);
  } else
    execute_sql("ANALYZE TABLE " + name_, thd);
}

void Table::Truncate(Thd1 *thd) {
  /* 99% truncate the some partition */
  if (type == PARTITION && rand_int(100) > 1) {
    table_mutex.lock();
    std::string part_name;
    auto part_table = static_cast<Partition *>(this);
    assert(part_table->number_of_part > 0);
    if (part_table->part_type == Partition::HASH ||
        part_table->part_type == Partition::KEY) {
      part_name = std::to_string(rand_int(part_table->number_of_part - 1));
    } else if (part_table->part_type == Partition::RANGE) {
      part_name =
          part_table->positions.at(rand_int(part_table->positions.size() - 1))
              .name;
    } else if (part_table->part_type == Partition::LIST) {
      part_name =
          part_table->lists.at(rand_int(part_table->lists.size() - 1)).name;
    }
    table_mutex.unlock();
    execute_sql("ALTER TABLE " + name_ + algorithm_lock() +
                    ", TRUNCATE PARTITION " + part_name,
                thd);
  } else {
    execute_sql("TRUNCATE TABLE " + name_, thd);
  }
}

/* add or drop average 10% of max partitions */
void Partition::AddDrop(Thd1 *thd) {
  if (part_type == KEY || part_type == HASH) {
    int new_partition =
        rand_int(options->at(Option::MAX_PARTITIONS)->getInt()) / 10;
    if (new_partition == 0)
      new_partition = 1;

    if (rand_int(1) == 0) {
      if (execute_sql("ALTER TABLE " + name_ + " ADD PARTITION PARTITIONS " +
                          std::to_string(new_partition),
                      thd)) {
        table_mutex.lock();
        number_of_part += new_partition;
        table_mutex.unlock();
      }
    } else {
      if (execute_sql("ALTER TABLE " + name_ + algorithm_lock() +
                          ", COALESCE PARTITION " +
                          std::to_string(new_partition),
                      thd)) {
        table_mutex.lock();
        number_of_part -= new_partition;
        table_mutex.unlock();
      }
    }
  } else if (part_type == RANGE) {
    /* drop partition, else add partition */
    if (rand_int(1) == 1) {
      table_mutex.lock();
      if (positions.size()) {
        auto par = positions.at(rand_int(positions.size() - 1));
        auto part_name = par.name;
        table_mutex.unlock();
        if (execute_sql("ALTER TABLE " + name_ + algorithm_lock() +
                            ", DROP PARTITION " + part_name,
                        thd)) {
          table_mutex.lock();
          number_of_part--;
          for (auto i = positions.begin(); i != positions.end(); i++) {
            if (i->name.compare(part_name) == 0) {
              positions.erase(i);
              break;
            }
          }
          table_mutex.unlock();
        }
      } else
        table_mutex.unlock();
    } else {
      /* add partition */
      table_mutex.lock();
      int first;
      int second;
      std::string par_name;
      if (positions.size()) {
        if (positions.size() > 1) {
          size_t pst = rand_int(positions.size() - 1, 1);

          if (positions.at(pst).range - positions.at(pst - 1).range <= 2) {
            table_mutex.unlock();
            return;
          }
          auto par = positions.at(pst);
          auto prev_par = positions.at(pst - 1);
          first = rand_int(par.range, prev_par.range);
          second = par.range;
          par_name = par.name;
        } else {
          auto par = positions.at(0);
          first = rand_int(par.range);
          second = par.range;
          par_name = par.name;
        }

        std::string sql = "ALTER TABLE " + name_ + " REORGANIZE PARTITION " +
                          par_name + " INTO ( PARTITION " + par_name +
                          "a VALUES LESS THAN " + "(" + std::to_string(first) +
                          "), PARTITION " + par_name + "b VALUES LESS THAN (" +
                          std::to_string(second) + "))";
        table_mutex.unlock();

        if (execute_sql(sql, thd)) {
          table_mutex.lock();
          for (auto i = positions.begin(); i != positions.end(); i++) {
            if (i->name.compare(par_name) == 0) {
              positions.erase(i);
              break;
            }
          }
          positions.emplace_back(par_name + "a", first);
          positions.emplace_back(par_name + "b", second);
          std::sort(positions.begin(), positions.end(),
                    Partition::compareRange);
          number_of_part++;
          table_mutex.unlock();
        }
      } else
        table_mutex.unlock();
    }
  } else if (part_type == LIST) {

    /* drop partition or add partition */
    if (rand_int(1) == 0) {
      table_mutex.lock();
      assert(lists.size() > 0);
      auto par = lists.at(rand_int(lists.size() - 1));
      auto part_name = par.name;
      table_mutex.unlock();
      if (execute_sql("ALTER TABLE " + name_ + algorithm_lock() +
                          ", DROP PARTITION " + part_name,
                      thd)) {
        table_mutex.lock();
        number_of_part--;
        for (auto i = lists.begin(); i != lists.end(); i++) {
          if (i->name.compare(part_name) == 0) {
            for (auto j : i->list)
              total_left_list.push_back(j);
            lists.erase(i);
            break;
          }
        }
        table_mutex.unlock();
      }

    } else {
      /* add partition */
      size_t number_of_records_in_partition =
          rand_int(options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt()) /
          rand_int(options->at(Option::MAX_PARTITIONS)->getInt(), 1);

      if (number_of_records_in_partition == 0)
        number_of_records_in_partition = 1;
      table_mutex.lock();
      if (number_of_records_in_partition > total_left_list.size()) {
        table_mutex.unlock();
        return;
      } else {
        std::vector<int> temp_list;
        while (temp_list.size() != number_of_records_in_partition) {
          auto curr = rand_int(total_left_list.size() - 1);
          int flag = false;
          for (auto l : temp_list) {
            if (l == curr)
              flag = true;
          }
          if (flag == false)
            temp_list.push_back(curr);
        }
        table_mutex.unlock();
        std::string new_part_name = "p" + std::to_string(rand_int(1000, 100));
        std::string sql = "ALTER TABLE " + name_ +
                          " ADD PARTITION (PARTITION " + new_part_name +
                          " VALUES IN (";
        for (size_t i = 0; i < temp_list.size(); i++) {
          sql += " " + std::to_string(temp_list.at(i));
          if (i != temp_list.size() - 1)
            sql += ",";
        }
        sql += "))";
        if (execute_sql(sql, thd)) {
          table_mutex.lock();
          number_of_part++;
          lists.emplace_back(new_part_name);
          for (auto l : temp_list) {
            lists.at(lists.size() - 1).list.push_back(l);
            total_left_list.erase(
                std::remove(total_left_list.begin(), total_left_list.end(), l),
                total_left_list.end());
          }
          table_mutex.unlock();
        }
      }
    }
  }
}

void Table::SetEncryption(Thd1 *thd) {
  std::string sql = "ALTER TABLE " + name_ + " ENCRYPTION = '";
  std::string enc = g_encryption[rand_int(g_encryption.size() - 1)];
  /* algorithm_lock() reads the HNSW index on a vector table */
  table_mutex.lock();
  sql += enc + "'" + "," + algorithm_lock();
  table_mutex.unlock();
  if (execute_sql(sql, thd)) {
    table_mutex.lock();
    encryption = enc;
    table_mutex.unlock();
  }
}

// todo pick relevant table //
void Table::SetTableCompression(Thd1 *thd) {
  std::string sql = "ALTER TABLE " + name_ + " COMPRESSION= '";
  std::string comp = g_compression[rand_int(g_compression.size() - 1)];
  table_mutex.lock();
  sql += comp + "'" + "," + algorithm_lock();
  table_mutex.unlock();
  if (execute_sql(sql, thd)) {
    table_mutex.lock();
    compression = comp;
    table_mutex.unlock();
  }
}

void Table::SetAlterEngine(Thd1 *thd) {
  table_mutex.lock();
  std::string sql =
      "ALTER TABLE " + name_ + " ENGINE=InnoDB," + algorithm_lock();
  table_mutex.unlock();
  execute_sql(sql, thd);
}

// todo pick relevent table//
void Table::ModifyColumn(Thd1 *thd) {
  std::string sql = "ALTER TABLE " + name_ + " MODIFY COLUMN ";
  Column *col = nullptr;
  /* store old value */
  int length = 0;
  std::string default_value;
  bool auto_increment = false;
  bool compressed = false; // percona type compressed

  /* before a column is picked: DropColumn deletes columns while it holds
   * table_mutex, so waiting for it after the pick could leave col dangling */
  table_mutex.lock();
  std::string algo_lock = algorithm_lock();
  table_mutex.unlock();

  // try maximum 50 times to get a valid column
  int i = 0;
  while (i < 50 && col == nullptr) {
    auto col1 = columns_->at(rand_int(columns_->size() - 1));
    if (!can_modify_column(col1)) {
      i++;
      continue;
    }
    switch (col1->type_) {
    case Column::BLOB:
    case Column::GENERATED:
    case Column::VARCHAR:
    case Column::CHAR:
    case Column::FLOAT:
    case Column::DOUBLE:
    case Column::INT:
    case Column::INTEGER:
      col = col1;
      length = col->length;
      auto_increment = col->auto_increment;
      compressed = col->compressed;
      col->mutex.lock(); // lock column so no one can modify it //
      break;
    case Column::VECTOR:
      /* ModifyVectorColumn() takes table_mutex, which must not be taken
       * while holding a column mutex */
      if (type == VECTOR) {
        static_cast<Vector_table *>(this)->ModifyVectorColumn(thd);
        return;
      }
      break;
      /* todo no support for BOOL INT so far */
    case Column::BOOL:
    case Column::COLUMN_MAX:
      break;
    }
    i++;
  }

  /* could not find a valid column to process */
  if (col == nullptr)
    return;

  if (col->length != 0)
    col->length = rand_int(g_max_columns_length, 0);

  if (col->auto_increment == true and rand_int(5) == 0)
    col->auto_increment = false;

  if (col->compressed == true and rand_int(4) == 0)
    col->compressed = false;
  else if (options->at(Option::NO_COLUMN_COMPRESSION)->getBool() == false &&
           (col->type_ == Column::BLOB || col->type_ == Column::GENERATED ||
            col->type_ == Column::VARCHAR))
    col->compressed = true;

  sql += " " + col->definition() + "," + algo_lock;

  /* if not successful rollback */
  if (!execute_sql(sql, thd)) {
    col->length = length;
    col->auto_increment = auto_increment;
    col->compressed = compressed;
  }

  col->mutex.unlock();
}

/* alter table drop column */
void Table::DropColumn(Thd1 *thd) {
  table_mutex.lock();

  /* do not drop last column */
  if (columns_->size() == 1) {
    table_mutex.unlock();
    return;
  }
  auto ps = rand_int(columns_->size() - 1); // position

  auto name = columns_->at(ps)->name_;

  if (rand_int(100, 1) <= options->at(Option::PRIMARY_KEY)->getInt() &&
      name.find("pkey") != std::string::npos) {
    table_mutex.unlock();
    return;
  }

  if (!can_drop_column(columns_->at(ps))) {
    table_mutex.unlock();
    return;
  }

  std::string sql = "ALTER TABLE " + name_ + " DROP COLUMN " + name + ",";

  sql += algorithm_lock();
  table_mutex.unlock();

  if (execute_sql(sql, thd)) {
    table_mutex.lock();

    std::vector<int> indexes_to_drop;
    for (auto id = indexes_->begin(); id != indexes_->end(); id++) {
      auto index = *id;

      for (auto id_col = index->columns_->begin();
           id_col != index->columns_->end(); id_col++) {
        auto ic = *id_col;
        if (ic->column->name_.compare(name) == 0) {
          if (index->columns_->size() == 1) {
            delete index;
            indexes_to_drop.push_back(id - indexes_->begin());
          } else {
            delete ic;
            index->columns_->erase(id_col);
          }
          break;
        }
      }
    }
    std::sort(indexes_to_drop.begin(), indexes_to_drop.end(),
              std::greater<int>());

    for (auto &i : indexes_to_drop) {
      indexes_->at(i) = indexes_->back();
      indexes_->pop_back();
    }
    // table->indexes_->erase(id);

    for (auto pos = columns_->begin(); pos != columns_->end(); pos++) {
      auto col = *pos;
      if (col->name_.compare(name) == 0) {
        col->mutex.lock();
        delete col;
        columns_->erase(pos);
        break;
      }
    }
    table_mutex.unlock();
  }
}

/* alter table add random column */
void Table::AddColumn(Thd1 *thd) {

  static auto no_use_virtual = opt_bool(NO_VIRTUAL_COLUMNS);
  static auto use_blob = !options->at(Option::NO_BLOB)->getBool();

  std::string sql = "ALTER TABLE " + name_ + " ADD COLUMN ";

  Column::COLUMN_TYPES col_type = Column::COLUMN_MAX;

  auto use_virtual = true;

  // lock table to create definition
  table_mutex.lock();

  if (no_use_virtual ||
      (columns_->size() == 1 && columns_->at(0)->auto_increment == true) ||
      !Generated_Column::has_base_column(this))
    use_virtual = false;

  while (col_type == Column::COLUMN_MAX) {
    /* new columns are in ratio of 3:2:1:1:1:1
     * INT:VARCHAR:CHAR:BLOB:BOOL:GENERATD */
    auto prob = rand_int(8);
    if (prob < 1)
      col_type = Column::INTEGER;
    else if (prob < 3)
      col_type = Column::INT;
    else if (prob < 5)
      col_type = Column::VARCHAR;
    else if (prob < 6)
      col_type = Column::CHAR;
    else if (prob < 7 && use_virtual)
      col_type = Column::GENERATED;
    else if (prob < 8)
      col_type = Column::BOOL;
    else if (prob < 9 && use_blob)
      col_type = Column::BLOB;
  }

  Column *tc;

  std::string name = "N" + std::to_string(rand_int(300));

  if (col_type == Column::GENERATED)
    tc = new Generated_Column(name, this);
  else if (col_type == Column::BLOB)
    tc = new Blob_Column(name, this);
  else
    tc = new Column(name, this, col_type);

  sql += tc->definition();

  std::string algo;
  std::string algo_lock = algorithm_lock(&algo);

  bool has_virtual_column = false;
  /* if a table has virtual column, We can not add AFTER */
  for (auto col : *columns_) {
    if (col->type_ == Column::GENERATED) {
      has_virtual_column = true;
      break;
    }
  }
  if (col_type == Column::GENERATED)
    has_virtual_column = true;

  if ((((algo == "INSTANT" || algo == "INPLACE") &&
        has_virtual_column == false && key_block_size == 1) ||
       (algo != "INSTANT" && algo != "INPLACE")) &&
      rand_int(10, 1) <= 7) {
    sql += " AFTER " + columns_->at(rand_int(columns_->size() - 1))->name_;
  }

  sql += ",";

  sql += algo_lock;

  table_mutex.unlock();

  if (execute_sql(sql, thd)) {
    table_mutex.lock();
    auto add_new_column =
        true; // check if there is already a column with this name
    for (auto col : *columns_) {
      if (col->name_.compare(tc->name_) == 0)
        add_new_column = false;
    }

    if (add_new_column)
      AddInternalColumn(tc);
    else
      delete tc;

    table_mutex.unlock();
  } else
    delete tc;
}

/* randomly drop some index of table */
void Table::DropIndex(Thd1 *thd) {
  std::unique_lock<std::shared_mutex> schema_lock(vector_schema_mutex,
                                                  std::defer_lock);
  std::unique_lock<std::mutex> metadata_lock(table_mutex);
  if (indexes_ != nullptr && indexes_->size() > 0) {
    auto index = indexes_->at(rand_int(indexes_->size() - 1));
    if (type == VECTOR && index->kind == Index::HNSW &&
        !schema_lock.try_lock())
      return;
    auto name = index->name_;
    std::string sql = "ALTER TABLE " + name_ + " DROP INDEX " + name + ",";
    sql += algorithm_lock();
    metadata_lock.unlock();
    if (execute_sql(sql, thd)) {
      metadata_lock.lock();
      for (size_t i = 0; i < indexes_->size(); i++) {
        auto ix = indexes_->at(i);
        if (ix->name_.compare(name) == 0) {
          delete ix;
          indexes_->at(i) = indexes_->back();
          indexes_->pop_back();
          break;
        }
      }
    }
  } else {
    metadata_lock.unlock();
    thd->thread_log << "no index to drop " + name_ << std::endl;
  }
}

/*randomly add some index on the table */
void Table::AddIndex(Thd1 *thd) {
  auto i = rand_int(1000);
  auto id = std::make_unique<Index>(name_ + std::to_string(i));

  static size_t max_columns = opt_int(INDEX_COLUMNS);
  std::unique_lock<std::mutex> metadata_lock(table_mutex);

  /* vector columns can't be in a regular index */
  size_t index_columns = 0;
  for (auto col : *columns_)
    if (col->type_ != Column::VECTOR)
      index_columns++;

  if (index_columns == 0)
    return;

  /* number of columns to be added */
  int no_of_columns = rand_int(
      (max_columns < index_columns ? max_columns : index_columns), 1);

  std::vector<int> col_pos; // position of columns

  /* pick some columns */
  while (col_pos.size() < (size_t)no_of_columns) {
    int current = rand_int(columns_->size() - 1);
    if (columns_->at(current)->type_ == Column::VECTOR)
      continue;
    /* auto-inc column should be first column in auto_inc_index */
    bool already_added = false;
    for (auto id : col_pos) {
      if (id == current)
        already_added = true;
    }
    if (!already_added)
      col_pos.push_back(current);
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
    id->AddInternalColumn(new Ind_col(col, column_desc)); // desc is set as true
  }

  std::string sql = "ALTER TABLE " + name_ + " ADD " + id->definition() + ",";
  sql += algorithm_lock();
  metadata_lock.unlock();

  if (execute_sql(sql, thd)) {
    metadata_lock.lock();
    auto do_not_add = false; // check if there is already a index with this name
    for (auto ind : *indexes_) {
      if (ind->name_.compare(id->name_) == 0)
        do_not_add = true;
    }
    if (!do_not_add)
      AddInternalIndex(id.release());
  }
}

void Table::IndexRename(Thd1 *thd) {
  std::unique_lock<std::shared_mutex> schema_lock(vector_schema_mutex,
                                                  std::defer_lock);
  std::unique_lock<std::mutex> metadata_lock(table_mutex);
  if (indexes_->size() == 0)
    metadata_lock.unlock();
  else {
    auto ps = rand_int(indexes_->size() - 1);
    auto index = indexes_->at(ps);
    if (type == VECTOR && index->kind == Index::HNSW &&
        !schema_lock.try_lock())
      return;
    auto name = index->name_;
    /* ALTER index to _rename or back to orignal_name */
    std::string new_name = "_rename";
    static auto s = new_name.size();
    if (name.size() > s &&
        name.substr(name.length() - s).compare("_rename") == 0)
      new_name = name.substr(0, name.length() - s);
    else
      new_name = name + new_name;
    std::string sql = "ALTER TABLE " + name_ + " RENAME INDEX " + name +
                      " To " + new_name + ",";
    sql += algorithm_lock();
    metadata_lock.unlock();
    if (execute_sql(sql, thd)) {
      metadata_lock.lock();
      for (auto &ind : *indexes_) {
        if (ind->name_.compare(name) == 0)
          ind->name_ = new_name;
      }
    }
  }
}

void Table::ColumnRename(Thd1 *thd) {
  std::unique_lock<std::shared_mutex> schema_lock(vector_schema_mutex,
                                                  std::defer_lock);
  std::unique_lock<std::mutex> metadata_lock(table_mutex);
  auto ps = rand_int(columns_->size() - 1);
  auto column = columns_->at(ps);
  if (type == VECTOR && column->type_ == Column::VECTOR &&
      !schema_lock.try_lock())
    return;
  auto name = column->name_;
  /* ALTER column to _rename or back to orignal_name */
  std::string new_name = "_rename";
  static auto s = new_name.size();
  if (name.size() > s && name.substr(name.length() - s).compare("_rename") == 0)
    new_name = name.substr(0, name.length() - s);
  else
    new_name = name + new_name;
  std::string sql = "ALTER TABLE " + name_ + " RENAME COLUMN " + name + " To " +
                    new_name + ",";
  sql += algorithm_lock();
  metadata_lock.unlock();
  if (execute_sql(sql, thd)) {
    metadata_lock.lock();
    for (auto &col : *columns_) {
      if (col->name_.compare(name) == 0)
        col->name_ = new_name;
    }
  }
}

/* alter table discard tablespace */
void Table::alter_discard_tablespace(Thd1 *thd) {
  if (!can_discard_tablespace())
    return;
  std::string sql = "ALTER TABLE " + name_ + " DISCARD TABLESPACE";
  execute_sql(sql, thd);
  /* Discarding the tablespace makes the table unusable, hence recreate the
   * table */
  DropCreate(thd);
}
