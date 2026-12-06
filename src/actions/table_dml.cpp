/* table DML actions */
#include "random_test_internal.hpp"

void Table::DeleteAllRows(Thd1 *thd) {
  std::string sql = "DELETE FROM " + name_;
  if (type == PARTITION && rand_int(100) < 98) {
    sql += " PARTITION (";
    auto part = static_cast<Partition *>(this);
    assert(part->number_of_part > 0);
    table_mutex.lock();
    if (part->part_type == Partition::RANGE) {
      sql += part->positions.at(rand_int(part->positions.size() - 1)).name;
      /* below randomness is added intentionally */
      for (int i = 0; i < rand_int(part->positions.size()); i++) {
        if (rand_int(5) == 1)
          sql += "," +
                 part->positions.at(rand_int(part->positions.size() - 1)).name;
      }
    } else if (part->part_type == Partition::KEY ||
               part->part_type == Partition::HASH) {
      sql += "p" + std::to_string(rand_int(part->number_of_part - 1));
      for (int i = 0; i < rand_int(part->number_of_part); i++) {
        if (rand_int(2) == 1)
          sql += ", p" + std::to_string(rand_int(part->number_of_part - 1));
      }
    } else if (part->part_type == Partition::LIST) {
      sql += part->lists.at(rand_int(part->lists.size() - 1)).name;
      /* below randomness is added intentionally */
      for (int i = 0; i < rand_int(part->lists.size()); i++) {
        if (rand_int(5) == 1)
          sql += "," + part->lists.at(rand_int(part->lists.size() - 1)).name;
      }
    }
    table_mutex.unlock();
    sql += ")";
  }
  execute_sql(sql, thd);
}

void Table::SelectAllRow(Thd1 *thd) {
  std::string sql = "SELECT * FROM " + name_;
  if (type == PARTITION && rand_int(100) < 98) {
    sql += " PARTITION (";
    auto part = static_cast<Partition *>(this);
    assert(part->number_of_part > 0);
    table_mutex.lock();
    if (part->part_type == Partition::RANGE) {
      sql += part->positions.at(rand_int(part->positions.size() - 1)).name;
      for (int i = 0; i < rand_int(part->positions.size()); i++) {
        if (rand_int(2) == 1)
          sql += "," +
                 part->positions.at(rand_int(part->positions.size() - 1)).name;
      }
    } else if (part->part_type == Partition::KEY ||
               part->part_type == Partition::HASH) {
      sql += "p" + std::to_string(rand_int(part->number_of_part - 1));
      for (int i = 0; i < rand_int(part->number_of_part); i++) {
        if (rand_int(2) == 1)
          sql += ", p" + std::to_string(rand_int(part->number_of_part - 1));
      }
    } else if (part->part_type == Partition::RANGE) {
      sql += part->lists.at(rand_int(part->lists.size() - 1)).name;
      for (int i = 0; i < rand_int(part->lists.size()); i++) {
        if (rand_int(2) == 1)
          sql += "," + part->lists.at(rand_int(part->lists.size() - 1)).name;
      }
    }
    sql += ")";
    table_mutex.unlock();
  }
  execute_sql(sql, thd);
}

void Table::DeleteRandomRow(Thd1 *thd) {
  table_mutex.lock();
  auto where = -1;
  bool only_bool = true;
  int pk_pos = -1;

  for (size_t i = 0; i < columns_->size(); i++) {
    auto col = columns_->at(i);
    if (col->type_ != Column::BOOL)
      only_bool = false;
    if (col->primary_key)
      pk_pos = i;
  }

  /* 50% time we use primary key column */
  if (pk_pos != -1 && rand_int(100) > 50)
    where = pk_pos;
  else {
    /* iterate over and over to find a valid column */
    while (where < 0) {
      auto col_pos = rand_int(columns_->size() - 1);
      switch (columns_->at(col_pos)->type_) {
      case Column::BOOL:
        if (only_bool || rand_int(1000) == 0)
          where = col_pos;
        break;
      case Column::INT:
      case Column::FLOAT:
      case Column::DOUBLE:
      case Column::VARCHAR:
      case Column::CHAR:
      case Column::BLOB:
      case Column::GENERATED:
        where = col_pos;
        break;
      case Column::INTEGER:
        if (rand_int(1000) < 10)
          where = col_pos;
        break;
      /* a vector column is never a WHERE column */
      case Column::VECTOR:
      case Column::COLUMN_MAX:
        break;
      }
    }
  }
  std::string sql = "DELETE FROM " + name_;

  if (type == PARTITION && rand_int(10) < 2) {
    sql += " PARTITION (";
    auto part = static_cast<Partition *>(this);
    assert(part->number_of_part > 0);
    if (part->part_type == Partition::RANGE) {
      sql += part->positions.at(rand_int(part->positions.size() - 1)).name;
    } else if (part->part_type == Partition::KEY ||
               part->part_type == Partition::HASH) {
      sql += "p" + std::to_string(rand_int(part->number_of_part - 1));
    } else if (part->part_type == Partition::LIST) {
      sql += part->lists.at(rand_int(part->lists.size() - 1)).name;
    }

    sql += ")";
  }
  sql += " WHERE " + columns_->at(where)->name_;

  auto prob = rand_int(100);
  if (prob <= 90)
    sql += " = " + columns_->at(where)->rand_value();
  else if (prob <= 92)
    sql += " >= " + columns_->at(where)->rand_value() + " AND " +
           columns_->at(where)->name_ +
           " <= " + columns_->at(where)->rand_value();
  else if (prob <= 96)
    sql += " IN (" + columns_->at(where)->rand_value() + "," +
           columns_->at(where)->rand_value() + ")";
  else if (prob <= 99)
    sql += " BETWEEN " + columns_->at(where)->rand_value() + " AND " +
           columns_->at(where)->rand_value();
  else
    sql += " LIKE " + prepare_like_string(columns_->at(where)->rand_value());

  table_mutex.unlock();
  execute_sql(sql, thd);
}

void Table::SelectRandomRow(Thd1 *thd) {
  table_mutex.lock();
  auto where = -1;
  while (where < 0) {
    auto col_pos = rand_int(columns_->size() - 1);
    switch (columns_->at(col_pos)->type_) {
    case Column::BOOL:
      if (rand_int(1000) < 10)
        where = col_pos;
      break;
    case Column::INT:
    case Column::FLOAT:
    case Column::DOUBLE:
    case Column::VARCHAR:
    case Column::CHAR:
    case Column::BLOB:
    case Column::GENERATED:
      where = col_pos;
      break;
    case Column::INTEGER:
      if (rand_int(1000) < 10)
        where = col_pos;
      break;
    /* a vector column is never a WHERE column */
    case Column::VECTOR:
    case Column::COLUMN_MAX:
      break;
    }
  }
  std::string sql = "SELECT * FROM " + name_;

  /* if it partition table randomly pick some partition */
  if (type == PARTITION && rand_int(10) < 2) {
    sql += " PARTITION (";
    auto part = static_cast<Partition *>(this);
    assert(part->number_of_part > 0);
    if (part->part_type == Partition::RANGE) {
      sql += part->positions.at(rand_int(part->positions.size() - 1)).name;
    } else if (part->part_type == Partition::KEY ||
               part->part_type == Partition::HASH) {
      sql += "p" + std::to_string(rand_int(part->number_of_part - 1));
    } else if (part->part_type == Partition::LIST) {
      sql += part->lists.at(rand_int(part->lists.size() - 1)).name;
    }

    sql += ")";
  }

  sql += " WHERE " + columns_->at(where)->name_;
  auto prob = rand_int(100);
  if (rand_int(1000) < 2)
    sql += " NOT BETWEEN " + columns_->at(where)->rand_value() + " AND " +
           columns_->at(where)->rand_value();
  else if (prob <= 90)
    sql += " = " + columns_->at(where)->rand_value();
  else if (prob <= 92)
    sql += " >= " + columns_->at(where)->rand_value();
  else if (prob <= 94)
    sql += " >= " + columns_->at(where)->rand_value() + " AND " +
           columns_->at(where)->name_ +
           " <= " + columns_->at(where)->rand_value();
  else if (prob <= 96)
    sql += " IN (" + columns_->at(where)->rand_value() + ", " +
           columns_->at(where)->rand_value() + ")";
  else if (prob <= 98)
    sql += " LIKE " + prepare_like_string(columns_->at(where)->rand_value());
  else
    sql += " BETWEEN " + columns_->at(where)->rand_value() + " AND " +
           columns_->at(where)->rand_value();

  table_mutex.unlock();
  execute_sql(sql, thd);
}

/* update random row */
void Table::UpdateRandomROW(Thd1 *thd) {
  std::shared_lock<std::shared_mutex> schema_lock(vector_schema_mutex,
                                                  std::defer_lock);
  if (type == VECTOR && !schema_lock.try_lock())
    return;

  table_mutex.lock();
  int set;
  while (true) {
    set = rand_int(columns_->size() - 1);
    if (columns_->at(set)->type_ != Column::GENERATED)
      break;
  }

  auto where = -1;
  while (where < 0) {
    auto col_pos = rand_int(columns_->size() - 1);
    switch (columns_->at(col_pos)->type_) {
    case Column::BOOL:
      if (rand_int(1000) < 10)
        where = col_pos;
      break;
    case Column::INT:
    case Column::FLOAT:
    case Column::DOUBLE:
    case Column::VARCHAR:
    case Column::CHAR:
    case Column::BLOB:
    case Column::GENERATED:
      where = col_pos;
      break;
    case Column::INTEGER:
      if (rand_int(1000) < 10)
        where = col_pos;
      break;
    /* a vector column is never a WHERE column */
    case Column::VECTOR:
    case Column::COLUMN_MAX:
      break;
    }
  }
  std::string sql = "UPDATE " + name_;

  if (type == PARTITION && rand_int(10) < 2) {
    sql += " PARTITION (";
    auto part = static_cast<Partition *>(this);
    assert(part->number_of_part > 0);
    if (part->part_type == Partition::RANGE) {
      sql += part->positions.at(rand_int(part->positions.size() - 1)).name;
    } else if (part->part_type == Partition::KEY ||
               part->part_type == Partition::HASH) {
      sql += "p" + std::to_string(rand_int(part->number_of_part - 1));
    }
    if (part->part_type == Partition::LIST) {
      sql += part->lists.at(rand_int(part->lists.size() - 1)).name;
    }

    sql += ")";
  }

  sql += " SET " + columns_->at(set)->name_ + " = " +
         columns_->at(set)->rand_value() + " WHERE ";

  /* if tables has pkey try to use that in where clause for 50% cases */
  for (size_t i = 0; i < columns_->size(); i++) {
    if (columns_->at(i)->primary_key && rand_int(100) <= 50) {
      where = i;
      break;
    }
  }
  auto prob = rand_int(100);
  if (prob <= 90)
    sql +=
        columns_->at(where)->name_ + " = " + columns_->at(where)->rand_value();
  else if (prob <= 92)
    sql += columns_->at(where)->name_ +
           " >= " + columns_->at(where)->rand_value() + " AND " +
           columns_->at(where)->name_ +
           " >= " + columns_->at(where)->rand_value();
  else if (prob <= 94)
    sql += columns_->at(where)->name_ + " IN (" +
           columns_->at(where)->rand_value() + "," +
           columns_->at(where)->rand_value() + ")";
  else if (prob <= 98)
    sql += columns_->at(where)->name_ + " BETWEEN " +
           columns_->at(where)->rand_value() + " AND " +
           columns_->at(where)->rand_value();
  else
    sql += columns_->at(where)->name_ + " LIKE " +
           prepare_like_string(columns_->at(where)->rand_value());

  table_mutex.unlock();
  execute_sql(sql, thd);
}

void Table::InsertRandomRow(Thd1 *thd) {
  std::shared_lock<std::shared_mutex> schema_lock(vector_schema_mutex,
                                                  std::defer_lock);
  if (type == VECTOR && !schema_lock.try_lock())
    return;

  table_mutex.lock();
  std::string vals = "";
  std::string type = "INSERT";

  type = rand_int(3) == 0 ? "INSERT" : "REPLACE";

  std::string sql = type + " INTO " + name_ + "  ( ";
  for (auto &column : *columns_) {
    sql += column->name_ + " ,";
    std::string val;
    if (column->type_ == Column::COLUMN_TYPES::GENERATED)
      val = "default";
    else
      val = column->rand_value();
    if (column->auto_increment == true && rand_int(100) < 10)
      val = "NULL";
    vals += " " + val + ",";
  }

  if (vals.size() > 0) {
    vals.pop_back();
    sql.pop_back();
  }
  sql += ") VALUES(" + vals;
  sql += " )";
  table_mutex.unlock();
  execute_sql(sql, thd);
}
