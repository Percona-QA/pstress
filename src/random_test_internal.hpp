/* Declarations shared by the files that implement random_test.hpp: run-wide
 * state and the helpers that more than one of them uses. Only those files
 * include this header. */
#ifndef __RANDOM_TEST_INTERNAL_HPP__
#define __RANDOM_TEST_INTERNAL_HPP__

#include "random_test.hpp"
#include "common.hpp"
#include "node.hpp"
#include <iomanip>
#include <regex>
#include <sstream>
#include <string>
#include <libgen.h>

#define CR_SERVER_GONE_ERROR 2006
#define CR_SERVER_LOST 2013

/* random.cpp: random number engine and the pool of random strings */
extern thread_local std::mt19937 rng;
extern std::vector<std::string> *random_strs;
/* seed of a thread, from INITIAL_SEED + STEP and the thread id */
int thread_seed(int thread_id);

/* random_test.cpp: run-wide state */
extern const std::string TABLE_PREFIX;
extern const std::string PARTITION_SUFFIX;
extern const std::string FK_SUFFIX;
extern const std::string TEMP_SUFFIX;
extern const std::string VECTOR_SUFFIX;
/* version of the metadata file format */
extern const int version;
/* range for random number int, integers, floats and double */
extern const int g_integer_range;
extern bool encrypted_temp_tables;
extern bool encrypted_sys_tablelspaces;
extern bool keyring_comp_status;
extern std::vector<Table *> *all_tables;
extern std::vector<std::string> g_undo_tablespace;
extern std::vector<std::string> g_encryption;
extern std::vector<std::string> g_compression;
extern std::vector<std::string> g_row_format;
extern std::vector<std::string> g_tablespace;
extern std::vector<std::string> locks;
extern std::vector<std::string> algorithms;
extern std::vector<int> g_key_block_size;
extern int g_max_columns_length;
extern int g_innodb_page_size;
/* sum of all option probabilities */
extern int sum_of_all_opts;
/* vector support: set by setup_vector() in sum_of_all_options() */
extern bool g_vector_enabled;
/* the server failed the HNSW probe */
extern bool g_vector_probe_failed;
extern std::mutex ddl_logs_write;
extern std::chrono::system_clock::time_point start_time;
extern std::atomic<bool> run_query_failed;
extern const int maximum_records_in_each_parititon_list;

/* executor.cpp */
bool get_check_result(const std::string &sql, Thd1 *thd);
std::string mysql_read_single_value(const std::string &sql, Thd1 *thd);

/* server_caps.cpp */
/* server version in number format, e.g. 8.0.26 -> 80026 */
int server_version();
/* false for vector tables while vector support is off */
bool table_enabled(const Table *table);
void setup_vector(Thd1 *thd);

/* option_weights.cpp */
int sum_sql_option_weights();

/* server_actions.cpp */
void alter_redo_logging(Thd1 *thd);
void create_alter_drop_undo(Thd1 *thd);

/* grammar.cpp */
void grammar_sql(std::vector<Table *> *all_tables, Thd1 *thd);

/* metadata.cpp */
std::string load_metadata_from_file();

#endif
