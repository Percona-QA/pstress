/* initial load: CREATE TABLE, bulk insert, secondary indexes and foreign
 * keys */
#include "random_test_internal.hpp"

/* generate random numbers to populate in primary and fk
@param[in] number_of_records
@param[out] vector containing unique elements */
static std::vector<int> generateUniqueRandomNumbers(int number_of_records) {

  std::unordered_set<int> unique_keys_set(number_of_records);

  int max_size =
      g_integer_range * options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt();

  while (unique_keys_set.size() < static_cast<size_t>(number_of_records)) {
    unique_keys_set.insert(rand_int(max_size, 1));
  }

  std::vector<int> unique_keys(unique_keys_set.begin(), unique_keys_set.end());
  return unique_keys;
}

bool Table::load(Thd1 *thd) {
  thd->ddl_query = true;
  if (!execute_sql(definition(false), thd)) {
    thd->thread_log << "Failed to create table " << name_ << std::endl;
    run_query_failed = true;
    return false;
  }

  /* load default data in table */
  if (!options->at(Option::JUST_LOAD_DDL)->getBool()) {

    thd->ddl_query = false;
    if (!InsertBulkRecord(thd))
      return false;
  }

  thd->ddl_query = true;
  if (!load_secondary_indexes(thd)) {
    return false;
  }

  if (this->type == Table::TABLE_TYPES::FK) {
    if (!static_cast<FK_table *>(this)->load_fk_constraint(thd)) {
      return false;
    }
  }

  if (run_query_failed) {
    thd->thread_log << "some other thread failed, Exiting. Please check logs "
                    << std::endl;
    return false;
  }

  return true;
}

bool Table::load_secondary_indexes(Thd1 *thd) {

  if (indexes_->size() == 0)
    return true;

  for (size_t i = 0; i < indexes_->size(); i++) {
    auto id = indexes_->at(i);
    if (i == auto_inc_index)
      continue;
    std::string sql = "ALTER TABLE " + name_ + " ADD " + id->definition();
    if (!execute_sql(sql, thd)) {
      thd->thread_log << "Failed to add index " << id->name_ << " on " << name_
                      << std::endl;
      run_query_failed = true;
      return false;
    }
  }

  return true;
}

bool FK_table::load_fk_constraint(Thd1 *thd) {

  std::string constraint = name_ + "_" + parent->name_;
  std::string pk;
  for (const auto &col : *parent->columns_) {
    if (col->primary_key == true) {
      pk = col->name_;
      break;
    }
  }
  assert(pk.size() > 0);

  std::string sql = "ALTER TABLE " + name_ + " ADD CONSTRAINT " + constraint +
                    " FOREIGN KEY (ifk_col) REFERENCES " + parent->name_ +
                    " (" + pk + ")";
  sql += " ON UPDATE " + enumToString(on_update);
  sql += " ON DELETE  " + enumToString(on_delete);

  if (!execute_sql(sql, thd)) {
    thd->thread_log << "Failed to add fk constraint "
                    << " on " << name_ << std::endl;
    run_query_failed = true;
    return false;
  }
  return true;
}

bool Table::InsertBulkRecord(Thd1 *thd) {
  bool is_list_partition = false;

  // if parent has no records, child can't have records
  if (type == FK) {
    if (static_cast<FK_table *>(this)->parent->number_of_initial_records == 0)
      number_of_initial_records = 0;
  }

  if (number_of_initial_records == 0)
    return true;

  std::string prepare_sql = "INSERT ";

  std::vector<int> fk_unique_keys;

  /* If a table has FK move its parent keys in fk_unique_keys */
  if (type == TABLE_TYPES::FK) {
    fk_unique_keys = std::move(thd->unique_keys);
  }
  if (has_pk()) {
    thd->unique_keys = generateUniqueRandomNumbers(number_of_initial_records);
  }

  /* ignore error in the case parition list  */
  if (type == PARTITION &&
      static_cast<Partition *>(this)->part_type == Partition::LIST) {
    is_list_partition = true;
  }

  if (is_list_partition)
    prepare_sql += "IGNORE ";

  prepare_sql += "INTO " + name_ + " (";

  assert(number_of_initial_records <=
         (g_integer_range *
          options->at(Option::INITIAL_RECORDS_IN_TABLE)->getInt()));

  for (const auto &column : *columns_) {
    prepare_sql += column->name_ + ", ";
  }

  prepare_sql.erase(prepare_sql.length() - 2);
  prepare_sql += ")";

  std::string values = " VALUES";
  int records = 0;

  while (records < number_of_initial_records) {
    std::string value = "(";
    for (const auto &column : *columns_) {
      /* For FK we get the unique value from the parent table unique vector */
      if (column->name_.find("fk_col") != std::string::npos) {
        value +=
            std::to_string(fk_unique_keys[rand_int(fk_unique_keys.size() - 1)]);
      } else if (column->type_ == Column::COLUMN_TYPES::GENERATED) {
        value += "DEFAULT";
      } else if (column->primary_key) {
        value += std::to_string(thd->unique_keys.at(records));
      } else if (column->auto_increment == true) {
        value += "NULL";
      } else if (column->type_ == Column::VECTOR) {
        /* the HNSW index is added after the load, so every value must have
         * the right dimension */
        value += static_cast<Vector_Column *>(column)->rand_vector_literal();
      } else if (is_list_partition && column->name_.compare("ip_col") == 0) {
        /* for list partition we insert only maximum possible value
         * todo modify rand_value to return list parititon range */
        value += std::to_string(
            rand_int(maximum_records_in_each_parititon_list *
                     options->at(Option::MAX_PARTITIONS)->getInt()));
      } else {
        value += column->rand_value();
      }

      value += ", ";
    }
    value.erase(value.size() - 2);
    value += ")";
    values += value;
    records++;
    if (values.size() > 1024 * 1024 || number_of_initial_records == records) {
      if (!execute_sql(prepare_sql + values, thd)) {
        ddl_logs_write.lock();
        thd->ddl_logs << "Bulk insert failed for table  " << name_ << std::endl;
        ddl_logs_write.unlock();
        run_query_failed = true;
        return false;
      }
      values = " VALUES";
    } else {
      values += ", ";
    }
  }

  return true;
}
