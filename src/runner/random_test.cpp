/*
 =========================================================
 #       Created by Rahul Malik, Percona LLC             #
 =========================================================
*/
#include "random_test.hpp"
#include "random_test_internal.hpp"
#include "common.hpp"
#include "node.hpp"
#include <iomanip>
#include <regex>
#include <sstream>
#include <string>
#include <libgen.h>

using namespace rapidjson;

const std::string TABLE_PREFIX = "tt_";
const std::string PARTITION_SUFFIX = "_p";
const std::string FK_SUFFIX = "_fk";
const std::string TEMP_SUFFIX = "_t";
const std::string VECTOR_SUFFIX = "_v";
const int version = 3;
/* range for random number int, integers, floats and double.
 more the value, less randomness.
 for example if it is 1. then there is very high chance of executing
 successful DML.
todo allow this option to be configured by user */
const int g_integer_range = 100;

bool encrypted_temp_tables = false;
bool encrypted_sys_tablelspaces = false;
bool keyring_comp_status = false;
std::vector<Table *> *all_tables = new std::vector<Table *>;
std::vector<std::string> g_undo_tablespace;
std::vector<std::string> g_encryption;
std::vector<std::string> g_compression = {"none", "zlib", "lz4"};
std::vector<std::string> g_row_format;
std::vector<std::string> g_tablespace;
std::vector<std::string> locks;
std::vector<std::string> algorithms;
std::vector<int> g_key_block_size;
int g_max_columns_length = 30;
int g_innodb_page_size;
int sum_of_all_opts = 0; // sum of all probablility
/* vector support: set by setup_vector() in sum_of_all_options() */
bool g_vector_enabled = false;
/* the server failed the HNSW probe */
bool g_vector_probe_failed = false;
std::mutex ddl_logs_write;
std::chrono::system_clock::time_point start_time =
    std::chrono::system_clock::now();

std::atomic<int> table_started(0);
std::atomic<size_t> check_failures(0);
std::atomic<size_t> table_completed(0);
std::atomic_flag lock_stream = ATOMIC_FLAG_INIT;
std::atomic<bool> run_query_failed(false);
/* partition type supported by system */
std::vector<Partition::PART_TYPE> Partition::supported;
const int maximum_records_in_each_parititon_list = 100;

/* return table pointer of matching table. This is only done during the
 * first step or during the prepare, so you would have only tables that are not
 * renamed  */
static Table *pick_table(Table::TABLE_TYPES type, int id) {
  std::string name = TABLE_PREFIX + std::to_string(id);
  if (type == Table::FK) {
    name += FK_SUFFIX;
  } else if (type == Table::PARTITION) {
    name += PARTITION_SUFFIX;
  } else if (type == Table::VECTOR) {
    name += VECTOR_SUFFIX;
  }
  for (auto const &table : *all_tables) {
    if (table->name_ == name)
      return table;
  }
  return nullptr;
}

/* check all tables and partition in the starting and if any check table false
 * return false */
static bool check_tables_partitions_preload(Table *table, Thd1 *thd) {
  size_t failures = 0;
  if (table->type == Table::PARTITION) {
    int partition_count;
    switch (static_cast<Partition *>(table)->part_type) {
    case Partition::LIST:
      partition_count = static_cast<Partition *>(table)->lists.size();
      for (int i = 0; i < partition_count; i++) {
        get_check_result("ALTER TABLE " + table->name_ + " CHECK PARTITION " +
                             static_cast<Partition *>(table)->lists[i].name,
                         thd) ||
            failures++;
      }
      break;
    case Partition::RANGE:
      partition_count = static_cast<Partition *>(table)->positions.size();
      for (int i = 0; i < partition_count; i++) {
        get_check_result("ALTER TABLE " + table->name_ + " CHECK PARTITION " +
                             static_cast<Partition *>(table)->positions[i].name,
                         thd) ||
            failures++;
      }
      break;
    case Partition::HASH:
    case Partition::KEY:
      partition_count = static_cast<Partition *>(table)->number_of_part;
      for (int i = 0; i < partition_count; i++) {
        get_check_result("ALTER TABLE " + table->name_ + " CHECK PARTITION p" +
                             std::to_string(i),
                         thd) ||
            failures++;
      }
      break;
    }
  } else {
    get_check_result("CHECK TABLE " + table->name_, thd) || failures++;
  }
  if (failures != 0) {
    check_failures++;
  }
  return failures == 0 ? true : false;
}

/* load metadata */
bool Thd1::load_metadata() {
  sum_of_all_opts = sum_of_all_options(this);

  auto seed = opt_int(INITIAL_SEED);
  seed += options->at(Option::STEP)->getInt();
  random_strs = random_strs_generator(seed);

  /*set seed for current step*/
  auto initial_seed = opt_int(INITIAL_SEED);
  initial_seed += options->at(Option::STEP)->getInt();
  rng.seed(initial_seed);

  /* create in-memory data for general tablespaces */
  create_in_memory_data();

  if (options->at(Option::STEP)->getInt() > 1 &&
      !options->at(Option::PREPARE)->getBool() &&
      !options->at(Option::FRESH_METADATA)->getBool()) {
    auto file = load_metadata_from_file();
    std::cout << "metadata loaded from " << file << std::endl;
  } else {
    create_database_tablespace(this);
    generate_metadata_for_tables();
    std::cout << "metadata created randomly" << std::endl;
  }

  if (options->at(Option::TABLES)->getInt() <= 0)
    throw std::runtime_error("no table to work on \n");

  bool has_vector_tables = false;
  for (auto table : *all_tables) {
    if (table->type != Table::VECTOR)
      continue;
    if (g_vector_probe_failed)
      throw std::runtime_error("the metadata has vector tables, but the server "
                               "has no HNSW vector index support");
    has_vector_tables = true;
    break;
  }

  /* with vector support off, disable_vector() already zeroed these options */
  if (vector_enabled() && !has_vector_tables) {
    opt_int_set(SELECT_VECTOR_ANN, 0);
    opt_int_set(ADD_DROP_VECTOR_INDEX, 0);
    opt_int_set(SET_HNSW_EF_SEARCH, 0);
    thread_log << "No vector tables: select-vector-ann, add-drop-vector-index "
                  "and set-hnsw-ef-search disabled" << std::endl;
  }
  sum_of_all_opts = sum_sql_option_weights();

  return 1;
}

/* return true if successful or error out in case of fail */
bool Thd1::run_some_query() {
  /* VECTOR after FK: the FK table takes the keys of its parent from
   * thd->unique_keys, which every bulk load overwrites */
  std::vector<Table::TABLE_TYPES> tableTypes = {Table::NORMAL, Table::FK,
                                                Table::PARTITION,
                                                Table::VECTOR};
  /* rng is thread_local: seed this thread's engine before the temporary and
   * initial table loads, which run in every thread. Thread 0 reseeds here
   * after load_metadata, so all threads start from the same derivation */
  rng.seed(thread_seed(thread_id));
  execute_sql("USE " + options->at(Option::DATABASE)->getString(), this);

  /* first create temporary tables metadata if requried */
  int temp_tables;
  if (options->at(Option::ONLY_TEMPORARY)->getBool())
    temp_tables = options->at(Option::TABLES)->getInt();
  else if (options->at(Option::NO_TEMPORARY)->getBool())
    temp_tables = 0;
  else
    temp_tables = options->at(Option::TABLES)->getInt() /
                  options->at(Option::TEMPORARY_PROB)->getInt();

  /* create temporary table */
  std::vector<Table *> *all_session_tables = new std::vector<Table *>;
  for (int i = 0; i < temp_tables; i++) {

    Table *table = Table::table_id(Table::TEMPORARY, i);
    if (!table->load(this))
      return false;
    all_session_tables->push_back(table);
  }

  /* prepare or fresh-metadata is passed, create all tables */
  if (options->at(Option::PREPARE)->getBool() ||
      options->at(Option::FRESH_METADATA)->getBool() ||
      options->at(Option::STEP)->getInt() == 1) {
    auto current = table_started++;

    while (current <= options->at(Option::TABLES)->getInt()) {
      /* first load normal table , then FK and then partition
       FK table uses thd->unique_key vector to pick random FK
       thd->unique_key is populated from primary key */

      for (const auto &tableType : tableTypes) {
        auto table = pick_table(tableType, current + 1);
        if (table == nullptr)
          continue;
        if (!table->load(this)) {
          return false;
        }
      table_completed++;
      }
      current = table_started++;
    }

    // wait for all tables to finish loading
    while (table_completed < all_tables->size()) {
      thread_log << "Waiting for all threds to finish initial load "
                 << std::endl;
      std::chrono::seconds dura(1);
      if (run_query_failed) {
        thread_log << "Some other thread failed, Exiting. Please check logs "
                   << std::endl;
        return false;
      }
      std::this_thread::sleep_for(dura);
    }
    /* table initial data is created delete , empty the unique_keys */
    this->unique_keys.resize(0);

  } else if (options->at(Option::CHECK_TABLE_PRELOAD)->getBool()) {
    int number_of_tables = all_tables->size();
    auto current = table_started++;

    while (current < number_of_tables) {
      auto table = all_tables->at(current);
      if (table_enabled(table))
        check_tables_partitions_preload(table, this);
      table_completed++;
      current = table_started++;
    }

    // wait for all tables to finish check table
    while (table_completed < all_tables->size()) {
      thread_log << "Waiting for all threds to finish check tables "
                 << std::endl;
      std::chrono::seconds dura(1);
      std::this_thread::sleep_for(dura);
    }
  }

  if (options->at(Option::JUST_LOAD_DDL)->getBool() ||
      options->at(Option::PREPARE)->getBool())
    return true;

  /*Print once on screen and in general logs */
  if (!lock_stream.test_and_set()) {
    std::stringstream s;
    if (check_failures > 0) {
      s << "Check table failed for " << check_failures << " "
        << (check_failures == 1 ? "table" : " tables")
        << ". Check thread logs for details \n ";
    }
    s << "Starting random load in " << options->at(Option::THREADS)->getInt()
      << " threads.\n";
    std::cout << s.str();
    this->ddl_logs << s.str();
  }

  auto sec = opt_int(NUMBER_OF_SECONDS_WORKLOAD);
  auto begin = std::chrono::system_clock::now();
  auto end =
      std::chrono::system_clock::time_point(begin + std::chrono::seconds(sec));

  /* set seed for current thread */
  set_seed(this);
  thread_log << " value of rand_int(100) " << rand_int(100) << std::endl;

  /* keep disabled vector tables in saved metadata, but never select them
   * for generic DML/DDL or grammar SQL */
  for (auto table : *all_tables) {
    if (table_enabled(table))
      all_session_tables->push_back(table);
  }
  if (all_session_tables->empty()) {
    delete all_session_tables;
    throw std::runtime_error("no eligible tables to work on");
  }

  /* action counts per option for this thread */
  struct Action_counts {
    unsigned long total = 0;
    unsigned long successful = 0;
    unsigned long skipped = 0;
  };
  Action_counts opt_feq[Option::MAX];

  static auto savepoint_prob = options->at(Option::SAVEPOINT_PRB_K)->getInt();

  int trx_left = 0;
  int current_save_point = 0;
  while (std::chrono::system_clock::now() < end) {


    /* check if we need to make sql as part of existing or new trx */
    if (trx_left > 0) {
      trx_left--;
      if (trx_left == 0) {
        if (rand_int(100, 1) > options->at(Option::COMMIT_PROB)->getInt()) {
          execute_sql("ROLLBACK", this);
        } else {
          execute_sql("COMMIT", this);
        }
        current_save_point = 0;
      } else {
        if (rand_int(1000) < savepoint_prob) {
          current_save_point++;
          execute_sql("SAVEPOINT SAVE" + std::to_string(current_save_point),
                      this);
        }

        /* 10% chances of rollbacking to savepoint */
        if (current_save_point > 0 && rand_int(10) == 1) {
          auto sv = rand_int(current_save_point, 1);
          execute_sql("ROLLBACK TO SAVEPOINT SAVE" + std::to_string(sv), this);
          current_save_point = sv - 1;
        }
      }
    }

    if (trx_left == 0 &&
        rand_int(1000) < options->at(Option::TRANSATION_PRB_K)->getInt()) {
      execute_sql("START TRANSACTION", this);
      trx_left = rand_int(options->at(Option::TRANSACTIONS_SIZE)->getInt(), 1);
    }

    auto table =
        all_session_tables->at(rand_int(all_session_tables->size() - 1));
    auto option = pick_some_option();
    ddl_query = options->at(option)->ddl == true ? true : false;
    /* helper statements and skipped actions must not count as successes */
    success = false;
    action_executed_sql = false;

    switch (option) {
    case Option::DROP_INDEX:
      table->DropIndex(this);
      break;
    case Option::ADD_INDEX:
      table->AddIndex(this);
      break;
    case Option::ADD_DROP_VECTOR_INDEX: {
      /* a vector table, not the table picked above */
      auto vector_table = pick_vector_table();
      if (vector_table != nullptr)
        vector_table->AddDropHnswIndex(this);
      break;
    }
    case Option::DROP_COLUMN:
      table->DropColumn(this);
      break;
    case Option::ADD_COLUMN:
      table->AddColumn(this);
      break;
    case Option::TRUNCATE:
      table->Truncate(this);
      break;
    case Option::DROP_CREATE:
      table->DropCreate(this);
      break;
    case Option::ALTER_TABLE_ENCRYPTION:
      table->SetEncryption(this);
      break;
    case Option::ALTER_ENGINE:
      table->SetAlterEngine(this);
      break;
    case Option::ALTER_TABLE_COMPRESSION:
      table->SetTableCompression(this);
      break;
    case Option::ALTER_COLUMN_MODIFY:
      table->ModifyColumn(this);
      break;
    case Option::SET_GLOBAL_VARIABLE:
      set_mysqld_variable(this);
      break;
    case Option::ALTER_TABLESPACE_ENCRYPTION:
      alter_tablespace_encryption(this);
      break;
    case Option::ALTER_DISCARD_TABLESPACE:
      table->alter_discard_tablespace(this);
      break;
    case Option::ALTER_TABLESPACE_RENAME:
      alter_tablespace_rename(this);
      break;
    case Option::SELECT_ALL_ROW:
      table->SelectAllRow(this);
      break;
    case Option::SELECT_ROW_USING_PKEY:
      table->SelectRandomRow(this);
      break;
    case Option::INSERT_RANDOM_ROW:
      table->InsertRandomRow(this);
      break;
    case Option::DELETE_ALL_ROW:
      table->DeleteAllRows(this);
      break;
    case Option::DELETE_ROW_USING_PKEY:
      table->DeleteRandomRow(this);
      break;
    case Option::UPDATE_ROW_USING_PKEY:
      table->UpdateRandomROW(this);
      break;
    case Option::OPTIMIZE:
      table->Optimize(this);
      break;
    case Option::CHECK_TABLE:
      table->Check(this);
      break;
    case Option::ADD_DROP_PARTITION:
      if (table->type == Table::PARTITION)
        static_cast<Partition *>(table)->AddDrop(this);
      break;
    case Option::ANALYZE:
      table->Analyze(this);
      break;
    case Option::RENAME_COLUMN:
      table->ColumnRename(this);
      break;
    case Option::RENAME_INDEX:
      table->IndexRename(this);
      break;
    case Option::ALTER_MASTER_KEY:
      execute_sql("ALTER INSTANCE ROTATE INNODB MASTER KEY", this);
      break;
    case Option::ALTER_ENCRYPTION_KEY:
      execute_sql("ALTER INSTANCE ROTATE INNODB SYSTEM KEY " +
                      std::to_string(rand_int(9)),
                  this);
      break;
    case Option::ALTER_GCACHE_MASTER_KEY:
      execute_sql("ALTER INSTANCE ROTATE GCACHE MASTER KEY", this);
      break;
    case Option::ALTER_INSTANCE_RELOAD_KEYRING:
      if (keyring_comp_status)
        execute_sql("ALTER INSTANCE RELOAD KEYRING", this);
      break;
    case Option::ROTATE_REDO_LOG_KEY:
      execute_sql("SELECT rotate_system_key(\"percona_redo\")", this);
      break;
    case Option::ALTER_REDO_LOGGING:
      alter_redo_logging(this);
      break;
    case Option::ALTER_DATABASE_ENCRYPTION:
      alter_database_encryption(this);
      break;
    case Option::UNDO_SQL:
      create_alter_drop_undo(this);
      break;
    case Option::GRAMMAR_SQL:
      grammar_sql(all_session_tables, this);
      break;
    case Option::SELECT_VECTOR_ANN:
      select_vector_ann(this);
      break;
    case Option::SET_HNSW_EF_SEARCH:
      set_hnsw_ef_search(this);
      break;

    default:
      throw std::runtime_error("invalid options");
    }

    options->at(option)->total_queries++;

    opt_feq[option].total++;
    if (!action_executed_sql) {
      options->at(option)->skipped_queries++;
      opt_feq[option].skipped++;
    } else if (success) {
      options->at(option)->success_queries++;
      opt_feq[option].successful++;
      success = false;
    }

    if (run_query_failed) {
      break;
    }
  } // while

  /* print options frequency in logs */
  for (int i = 0; i < Option::MAX; i++) {
    if (opt_feq[i].total > 0)
      thread_log << options->at(i)->help << ", total=>" << opt_feq[i].total
                 << ", success=> " << opt_feq[i].successful
                 << ", skipped=> " << opt_feq[i].skipped << std::endl;
  }

  /* cleanup session temporary tables tables */
  for (auto &table : *all_session_tables)
    if (table->type == Table::TEMPORARY)
      delete table;
  delete all_session_tables;
  return true;
}
