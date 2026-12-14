#ifndef __RANDOM_HPP__
#define __RANDOM_HPP__

#include "common.hpp"
#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstring>
#include <document.h>
#include <filereadstream.h>
#include <fstream>
#include <iostream>
#include <memory> //shared_ptr
#include <mutex>
#include <mysql.h>
#include <prettywriter.h>
#include <random>
#include <sstream>
#include <string.h>
#include <unordered_set>
#include <vector>
#include <writer.h>
#include <unordered_map>
#include <limits>
#include <shared_mutex>
#define INNODB_16K_PAGE_SIZE 16
#define INNODB_8K_PAGE_SIZE 8
#define INNODB_32K_PAGE_SIZE 32
#define INNODB_64K_PAGE_SIZE 64
#define MAX_PATH 512
#define MIN_SEED_SIZE 10000
#define MAX_SEED_SIZE 100000
#define MAX_RANDOM_STRING_SIZE 32
#define DESC_INDEXES_IN_COLUMN 34
#define MYSQL_8 8.0

#define opt_int(a) options->at(Option::a)->getInt();
#define opt_int_set(a, b) options->at(Option::a)->setInt(b);
#define opt_bool(a) options->at(Option::a)->getBool();
#define opt_string(a) options->at(Option::a)->getString()

int rand_int(int upper, int lower = 0);
std::string rand_float(float upper, float lower = 0);
std::string rand_double(double upper, double lower = 0);
std::string rand_string(int upper, int lower = 0);

struct Table;
class Column {
public:
  enum COLUMN_TYPES {
    /* interger type columns are small ints. they are used for LIST
             PARTITION */
    INTEGER,
    INT,
    CHAR,
    VARCHAR,
    FLOAT,
    DOUBLE,
    BOOL,
    BLOB,
    GENERATED,
    VECTOR,
    COLUMN_MAX // should be last
  } type_;
  /* used to create new table/alter table add column*/
  Column(std::string name, Table *table, COLUMN_TYPES type);

  Column(Table *table, COLUMN_TYPES type) : type_(type), table_(table){};

  Column(std::string name, std::string type, Table *table)
      : type_(col_type(type)), name_(name), table_(table){};

  std::string definition();
  /* return random value of that column */
  virtual std::string rand_value();
  /* return string to call type */
  static const std::string col_type_to_string(COLUMN_TYPES type);
  /* return column type from a string */
  COLUMN_TYPES col_type(std::string type);
  /* used to create_metadata */
  template <typename Writer> void Serialize(Writer &writer) const;
  /* return the clause of column */
private:
  virtual std::string clause() {
    if (unsigned_big)
      return "BIGINT UNSIGNED";
    std::string str = col_type_to_string(type_);
    if (length > 0)
      str += "(" + std::to_string(length) + ")";
    return str;
  };

public:
  virtual ~Column(){};
  std::string name_;
  std::mutex mutex;
  bool null = false;
  int length = 0;
  std::string default_value;
  bool primary_key = false;
  bool auto_increment = false;
  bool compressed = false; // percona type compressed
  /* INT column created as BIGINT UNSIGNED, used for the primary key of vector
   * tables. Values stay in the INT range */
  bool unsigned_big = false;
  std::vector<int> unique_values;
  Table *table_;
};

struct Blob_Column : public Column {
  Blob_Column(std::string name, Table *table);
  Blob_Column(std::string name, Table *table, std::string sub_type_);
  std::string sub_type; // sub_type can be tiny, medium, large blob
  std::string clause() { return sub_type; };
  std::string rand_value() { return "\'" + rand_string(1000) + "\'"; }
  template <typename Writer> void Serialize(Writer &writer) const;
};

/* VECTOR(dim) column. It is never part of a regular index and never used in a
 * WHERE clause */
struct Vector_Column : public Column {
  /* new column with random dimension, name is prefixed with 'e' */
  Vector_Column(std::string name, Table *table);
  /* constructor used by load_metadata */
  Vector_Column(std::string name, Table *table, int dim);
  template <typename Writer> void Serialize(Writer &writer) const;

  std::string clause() { return "VECTOR(" + std::to_string(dim) + ")"; };
  /* value for INSERT/UPDATE, always with dim dimensions. Invalid-dimension
   * testing belongs to ANN queries so concurrent index drops cannot leave
   * short vectors behind. Caller holds table_mutex or is the only user of
   * the table (initial load) */
  std::string rand_value();
  /* vector literal with dim dimensions: uniform, normal, a duplicate from a
   * small per-column pool, zero, or a point near one of a few cluster centres */
  std::string rand_vector_literal();
  /* uniform random vector literal with dim dimensions */
  std::string uniform_vector_literal();
  /* normal random vector literal with dim dimensions, mean 0, stddev 100/3 */
  std::string normal_vector_literal();
  /* zero vector literal with dim dimensions */
  std::string zero_vector_literal();

  /* STRING_TO_VECTOR('[a,b,...]') or TO_VECTOR('[a,b,...]') */
  static std::string to_literal(const std::vector<float> &values);
  /* parse the text form "[1.00000e+00,2.00000e+00]" returned by FROM_VECTOR()
   * or VECTOR_TO_STRING(), false if it is not a vector */
  static bool parse(const std::string &text, std::vector<float> &values);
  /* literal of the parsed vector plus noise in [-noise, noise] per dimension */
  std::string literal_with_noise(std::vector<float> values, float noise = 1);

  int dim;

private:
  /* deterministic vector number n of the pool or of the cluster centres. It
   * only depends on n, dim and the table name, so it is safe without a lock,
   * the same in every step and valid after the dimension changes */
  std::vector<float> seeded_vector(int n) const;
  std::vector<float> rand_vector() const;
  /* seed of the pool and the cluster centres, from the table name */
  size_t seed_base;
};

struct Generated_Column : public Column {

  /* constructor for new random generated column */
  Generated_Column(std::string name, Table *table);

  /* constructor used to prepare metadata */
  Generated_Column(std::string name, Table *table, std::string clause,
                   std::string sub_type);

  template <typename Writer> void Serialize(Writer &writer) const;

  /* true if table has a column a new generated column can be based on */
  static bool has_base_column(const Table *table);

  std::string str;
  std::string clause() { return str; };
  std::string rand_value();
  ~Generated_Column(){};
  COLUMN_TYPES g_type; // sub type can be blob,int, varchar
  COLUMN_TYPES generate_type() { return g_type; };
};

struct Ind_col {
  Ind_col(Column *c, bool d);
  template <typename Writer> void Serialize(Writer &writer) const;
  Column *column;
  bool desc = false;
  int length = 0;
};

struct Index {
  /* REGULAR is a btree index, HNSW a vector index on one VECTOR column */
  enum KIND { REGULAR, HNSW };

  Index(std::string n);
  void AddInternalColumn(Ind_col *column);
  template <typename Writer> void Serialize(Writer &writer) const;
  ~Index();

  std::string definition();
  /* " TYPE|USING hnsw [(M = m, metric = x)]" part of an HNSW index
   * definition, shared by the inline and the CREATE VECTOR INDEX forms */
  std::string hnsw_type_clause();
  static const std::string kind_to_string(KIND kind);
  static KIND string_to_kind(const std::string &str);

  std::string name_;
  std::vector<Ind_col *> *columns_;
  KIND kind = REGULAR;
  int m = 0;          // HNSW M option, 0 means not given (server default)
  std::string metric; // HNSW metric option, empty means not given
};

struct Thd1 {
  Thd1(int id, std::ofstream &tl, std::ofstream &ddl_l, std::ofstream &client_l,
       MYSQL *c, std::atomic<unsigned long long> &p,
       std::atomic<unsigned long long> &f)
      : thread_id(id), thread_log(tl), ddl_logs(ddl_l), client_log(client_l),
        conn(c), performed_queries_total(p), failed_queries_total(f){};

  bool run_some_query(); // create default tables and run random queries
  bool load_metadata();  // load metada of tool in memory

  int thread_id;
  int seed;
  std::ofstream &thread_log;
  std::ofstream &ddl_logs;
  std::ofstream &client_log;
  MYSQL *conn;
  std::atomic<unsigned long long> &performed_queries_total;
  std::atomic<unsigned long long> &failed_queries_total;
  std::shared_ptr<MYSQL_RES> result; // result set of sql
  bool ddl_query = false;     // is the query ddl
  bool success = false;       // if the sql is successfully executed
  bool action_executed_sql = false; // SQL sent by the current workload action
  int max_con_fail_count = 0; // consecutive failed queries

  /* for loading Bulkdata, Primary key of current table is stored in this vector
   * which  is used for the FK tables  */
  std::vector<int> unique_keys;
  int query_number = 0;
};

/* Table basic properties */
struct Table {
  enum TABLE_TYPES { PARTITION, NORMAL, TEMPORARY, FK, VECTOR } type;

  Table(std::string n);
  static Table *table_id(TABLE_TYPES choice, int id);
  std::string definition(bool with_index = true);
  /* add secondary indexes */
  bool load_secondary_indexes(Thd1 *thd);
  /* execute table definition, Bulk data and then secondary index */
  bool load(Thd1 *thd);
  static std::string &prepare_like_string(std::string &&str);
  /* methods to create table of choice */
  void AddInternalColumn(Column *column) { columns_->push_back(column); }
  void AddInternalIndex(Index *index) { indexes_->push_back(index); }
  virtual void CreateDefaultColumn();
  /* add up to --columns random columns, the first one can be the primary key
   * if pk_allowed. At most one column is auto_increment */
  void CreateRandomColumns(bool pk_allowed, bool has_auto_increment);
  virtual void CreateDefaultIndex();
  /* " LOCK=x, ALGORITHM=y" for ALTER TABLE, see pick_algorithm_lock() */
  virtual std::string algorithm_lock(std::string *const algo = nullptr,
                                     std::string *const lock = nullptr);
  /* what the table actions may do to this table */
  virtual bool can_drop_column(const Column *) const { return true; }
  virtual bool can_modify_column(const Column *) const { return true; }
  virtual bool can_discard_tablespace() const { return true; }
  void CopyDefaultColumn(Table *table);
  void CopyDefaultIndex(Table *table);
  void DropCreate(Thd1 *thd);
  void Optimize(Thd1 *thd);
  void Analyze(Thd1 *thd);
  void Check(Thd1 *thd);
  void Truncate(Thd1 *thd);
  void SetEncryption(Thd1 *thd);
  void SetEncryptionInplace(Thd1 *thd);
  void SetTableCompression(Thd1 *thd);
  void SetAlterEngine(Thd1 *thd);
  void ModifyColumn(Thd1 *thd);
  void InsertRandomRow(Thd1 *thd);
  bool InsertBulkRecord(Thd1 *thd);
  void DropColumn(Thd1 *thd);
  void AddColumn(Thd1 *thd);
  void DropIndex(Thd1 *thd);
  void AddIndex(Thd1 *thd);
  void alter_discard_tablespace(Thd1 *thd);
  void DeleteRandomRow(Thd1 *thd);
  void UpdateRandomROW(Thd1 *thd);
  void SelectRandomRow(Thd1 *thd);
  void SelectAllRow(Thd1 *thd);
  void DeleteAllRows(Thd1 *thd);
  void ColumnRename(Thd1 *thd);
  void IndexRename(Thd1 *thd);
  template <typename Writer> void Serialize(Writer &writer) const;
  virtual ~Table();

  std::string name_;
  std::string engine;
  std::string row_format;
  std::string tablespace;
  std::string compression;
  std::string encryption = "N";
  int key_block_size = 0;
  int number_of_initial_records;
  /* index created with the table, it holds the auto_inc column. Others are
   * added after the initial load */
  size_t auto_inc_index = std::numeric_limits<size_t>::max();
  // std::string data_directory; todo add corressponding code
  std::vector<Column *> *columns_;
  std::vector<Index *> *indexes_;
  std::mutex table_mutex;
  /* serialize vector dimension/index/name changes and table recreation
   * against each other and in-flight vector DML. DML takes shared ownership.
   * Skip a busy action: waiting here could stop a worker with an open
   * transaction from releasing the MDL a DDL needs. Targeted index/column
   * actions may try while holding table_mutex, since try_lock never waits. */
  std::shared_mutex vector_schema_mutex;

  const std::string get_type() const {
    switch (type) {
    case NORMAL:
      return "NORMAL";
      break;
    case PARTITION:
      return "PARTITION";
    case TEMPORARY:
      return "TEMPORARY";
    case FK:
      return "FK";
    case VECTOR:
      return "VECTOR";
    }
    return "FAIL";
  };
  bool has_pk () const ;
  /* the HNSW index of the table, nullptr if there is none. Caller holds
   * table_mutex */
  Index *hnsw_index() const;

  void set_type(std::string s) {
    if (s.compare("PARTITION") == 0)
      type = PARTITION;
    else if (s.compare("NORMAL") == 0)
      type = NORMAL;
    else if (s.compare("TEMPORARY") == 0)
      type = TEMPORARY;
    else if (s.compare("FK") == 0)
      type = FK;
    else if (s.compare("VECTOR") == 0)
      type = VECTOR;
  };
};


/* Fk table */
struct FK_table : Table {
  FK_table(std::string n) : Table(n) {
  };

  /* conustructor used for load_metadata */
  FK_table(std::string n, std::string on_update, std::string on_delete)
      : Table(n) {
    set_refrence(on_update, on_delete);
  }

  /* current only used for step 1. So we do not store in metadata.
   Used to get distince keys of pkey table */
  Table* parent;
  bool load_fk_constraint(Thd1 *thd);

  void pickRefrence(Table *table) {
    on_delete = getRandomForeignKeyAction(table);
    on_update = getRandomForeignKeyAction(table);
  }

  enum class ForeignKeyAction {
    RESTRICT,
    CASCADE,
    SET_NULL,
    NO_ACTION
  };
  std::string enumToString(ForeignKeyAction value) const {
    switch (value) {
    case ForeignKeyAction::RESTRICT:
      return "RESTRICT";
    case ForeignKeyAction::CASCADE:
      return "CASCADE";
    case ForeignKeyAction::SET_NULL:
      return "SET NULL";
    case ForeignKeyAction::NO_ACTION:
      return "NO ACTION";
    default:
      return "Unknown";
    }
  }
  // Function to convert string to enum
  ForeignKeyAction stringToEnum(const std::string &str) {
    static const std::unordered_map<std::string, ForeignKeyAction> enumMap = {
        {"RESTRICT", ForeignKeyAction::RESTRICT},
        {"CASCADE", ForeignKeyAction::CASCADE},
        {"SET NULL", ForeignKeyAction::SET_NULL},
        {"NO ACTION", ForeignKeyAction::NO_ACTION}};

    auto it = enumMap.find(str);
    if (it != enumMap.end()) {
      return it->second;
    }

    // Throw an exception if the string does not correspond to any enum value
    throw std::invalid_argument("Invalid enum value: " + str);
  }
  ForeignKeyAction on_update;
  ForeignKeyAction on_delete;

  ForeignKeyAction getRandomForeignKeyAction(Table *table) {
    /* if a table has a virtual generated column and if any of the base column
     * column use RESTRICT */

    for (const auto &col : *table->columns_) {
      if (col->type_ == Column::COLUMN_TYPES::GENERATED) {
        const std::string &clause =
            static_cast<Generated_Column *>(col)->clause();
        if (clause.find("fk_col") != std::string::npos &&
            clause.find("STORED") != std::string::npos) {
          return ForeignKeyAction::RESTRICT;
        }
      }
    }

    int randomValue = rand_int(static_cast<int>(ForeignKeyAction::NO_ACTION));
    return static_cast<ForeignKeyAction>(randomValue);
  }

  void set_refrence(std::string on_update_str, std::string on_delete_str) {
    on_update = stringToEnum(on_update_str);
    on_delete = stringToEnum(on_delete_str);
  }
};

/* Partition table */
struct Partition : public Table {
public:
  enum PART_TYPE { RANGE, LIST, HASH, KEY } part_type;

  Partition(std::string n);

  Partition(std::string n, std::string part_type_, int number_of_part_);

  /* add drop partitions */
  void AddDrop(Thd1 *thd);
  ~Partition() {}

  const std::string get_part_type() const {
    switch (part_type) {
    case LIST:
      return "LIST";
    case RANGE:
      return "RANGE";
    case HASH:
      return "HASH";
    case KEY:
      return "KEY";
    }
    return "FAIL";
  }

  void set_part_type(const std::string &sb_type) {
    if (sb_type.compare("LIST") == 0)
      part_type = LIST;
    else if (sb_type.compare("RANGE") == 0)
      part_type = RANGE;
    else if (sb_type.compare("HASH") == 0)
      part_type = HASH;
    else if (sb_type.compare("KEY") == 0)
      part_type = KEY;
  }
  int number_of_part;
  /* type of partition supported for current run */
  static std::vector<PART_TYPE> supported;
  /* how ranges are distributed */

  /* Used by Range Parititon */
  struct Range {
    Range(std::string n, int r) : name(n), range(r){};
    std::string name;
    int range;
  };
  std::vector<Range> positions;
  static bool compareRange(Range P1, Range P2) { return P1.range < P2.range; }

  /* Used by List Partition */
  struct List {
    List(std::string n) : name(n){};
    std::string name;
    std::vector<int> list;
  };
  std::vector<int> total_left_list;
  std::vector<List> lists;
};

/* Temporary table */
struct Temporary_table : Table {
  Temporary_table(std::string n) : Table(n){};
  Temporary_table(const Temporary_table &table) : Table(table.name_){};
};

/* true if the run uses VECTOR columns, HNSW indexes and ANN search. Set once
by sum_of_all_options() before any table is created */
bool vector_enabled();
/* microseconds since the epoch of the moment the query start offsets in the
 * thread logs (--log-query-duration) count from */
long long log_start_time_us();
/* Vector table: BIGINT UNSIGNED primary key, one VECTOR NOT NULL column, the
 * usual random columns and regular indexes, and an HNSW index on the vector
 * column. The primary key and the vector column can be renamed, so they are
 * found through the model, not by name */
struct Vector_table : Table {
  Vector_table(std::string n) : Table(n){};

  void CreateDefaultColumn() override;
  void CreateDefaultIndex() override;
  /* while the table has an HNSW index, never LOCK=NONE and never
   * ALGORITHM=INSTANT: the server refuses both. Caller holds table_mutex */
  std::string algorithm_lock(std::string *const algo = nullptr,
                             std::string *const lock = nullptr) override;
  /* like algorithm_lock(), for a statement that leaves the table with an
   * HNSW index, e.g. one that adds it. Does not read the model */
  std::string hnsw_algorithm_lock(std::string *const algo = nullptr,
                                  std::string *const lock = nullptr);
  /* the primary key column and the vector column can't be dropped, the
   * primary key column can't be modified */
  bool can_drop_column(const Column *col) const override;
  bool can_modify_column(const Column *col) const override;
  bool can_discard_tablespace() const override { return false; }

  /* the primary key column, nullptr if there is none. Caller holds
   * table_mutex */
  Column *pk_column() const;
  /* the vector column, nullptr if there is none. Caller holds table_mutex */
  Vector_Column *vector_column() const;
  /* new HNSW index model on the vector column with random M and metric
   * options, not added to the table. nullptr if there is no vector column.
   * Caller holds table_mutex */
  Index *new_hnsw_index(const std::string &name) const;

  /* drop the HNSW index if the table has one, else add one. A nullable vector
   * column is made NOT NULL in the same ALTER TABLE */
  void AddDropHnswIndex(Thd1 *thd);
  /* MODIFY COLUMN of the vector column, called by ModifyColumn(). Changes
   * the dimension at a low rate and toggles NULL / NOT NULL while the table
   * has no HNSW index */
  void ModifyVectorColumn(Thd1 *thd);
};

/* random vector table from all_tables, nullptr if none or support is off */
Vector_table *pick_vector_table();

int set_seed(Thd1 *thd);
int sum_of_all_options(Thd1 *thd);
int sum_of_all_server_options();
Option::Opt pick_some_option();
std::vector<std::string> *random_strs_generator(unsigned long int seed);
bool load_metadata(Thd1 *thd);

/* Execute SQL and update thd variables
param[in] sql	 	query that we want to execute
param[in/out] thd	Thd used to execute sql
*/
bool execute_sql(const std::string &sql, Thd1 *thd);

void save_metadata_to_file();
void clean_up_at_end();
void alter_tablespace_encryption(Thd1 *thd);
void alter_tablespace_rename(Thd1 *thd);
void set_mysqld_variable(Thd1 *thd);
/* ORDER BY DISTANCE() LIMIT k on a random vector table */
void select_vector_ann(Thd1 *thd);
/* SET SESSION innodb_hnsw_ef_search */
void set_hnsw_ef_search(Thd1 *thd);
void add_server_options(std::string str);
void alter_database_encryption(Thd1 *thd);
void create_in_memory_data();
void generate_metadata_for_tables();
void create_database_tablespace(Thd1 *thd);
#endif
