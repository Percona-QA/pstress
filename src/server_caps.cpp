/* server version and the vector support probe */
#include "random_test_internal.hpp"

/* return server version in number format
 Example 8.0.26 -> 80026
 Example 5.7.35 -> 50735
*/
static int get_server_version() {
  std::string ps_base = mysql_get_client_info();
  unsigned long major = 0, minor = 0, version = 0;
  std::size_t major_p = ps_base.find(".");
  if (major_p != std::string::npos)
    major = stoi(ps_base.substr(0, major_p));

  std::size_t minor_p = ps_base.find(".", major_p + 1);
  if (minor_p != std::string::npos)
    minor = stoi(ps_base.substr(major_p + 1, minor_p - major_p));

  std::size_t version_p = ps_base.find(".", minor_p + 1);
  if (version_p != std::string::npos)
    version = stoi(ps_base.substr(minor_p + 1, version_p - minor_p));
  else
    version = stoi(ps_base.substr(minor_p + 1));
  auto server_version = major * 10000 + minor * 100 + version;
  return server_version;
}

/* return server version in number format
 Example 8.0.26 -> 80026
 Example 5.7.35 -> 50735
*/
int server_version() {
  static int sv = get_server_version();
  return sv;
}

bool vector_enabled() { return g_vector_enabled; }

bool table_enabled(const Table *table) {
  return table->type != Table::VECTOR || vector_enabled();
}

/* options that only make sense with vector support. They are zeroed when
 * vector support is off, and passing one of them on the command line asks for
 * vector support explicitly */
static const std::vector<Option::Opt> &vector_options() {
  static const std::vector<Option::Opt> opts = {
      Option::VECTOR_PROB, Option::VECTOR_MAX_DIM, Option::SELECT_VECTOR_ANN,
      Option::SET_HNSW_EF_SEARCH, Option::ADD_DROP_VECTOR_INDEX};
  return opts;
}

/* turn vector support off, log the reason once to stdout and the general log */
static void disable_vector(Thd1 *thd, const std::string &reason) {
  g_vector_enabled = false;
  for (auto o : vector_options()) {
    if (options->at(o)->getType() == Option::INT)
      options->at(o)->setInt(0);
  }
  std::string msg = "Vector support disabled: " + reason;
  std::cout << msg << std::endl;
  thd->ddl_logs << msg << std::endl;
}

/* decide if the run uses vector tables. Probe the server for HNSW support
 * unless vector is already turned off by the options */
void setup_vector(Thd1 *thd) {
  /* checked before disable_vector() zeroes it. Above the server maximum the
   * CREATE TABLE of a vector table fails and the initial load aborts */
  if (options->at(Option::VECTOR_MAX_DIM)->getInt() < 1 ||
      options->at(Option::VECTOR_MAX_DIM)->getInt() > MAX_VECTOR_DIMENSIONS)
    throw std::runtime_error(
        "invalid range for --vector-max-dim. Choose between 1 and " +
        std::to_string(MAX_VECTOR_DIMENSIONS));

  std::string engine = opt_string(ENGINE);
  std::transform(engine.begin(), engine.end(), engine.begin(), ::toupper);

  if (options->at(Option::NO_VECTOR)->getBool()) {
    disable_vector(thd, "--no-vector");
    return;
  }
  if (engine.compare("INNODB") != 0) {
    disable_vector(thd, "engine " + engine + " is not InnoDB");
    return;
  }
  if (options->at(Option::ONLY_TEMPORARY)->getBool()) {
    disable_vector(thd, "--only-temp-tables");
    return;
  }
  if (options->at(Option::ONLY_PARTITION)->getBool()) {
    disable_vector(thd, "--only-partition-tables");
    return;
  }

  /* mysql_read_single_value() returns an empty string on error */
  auto ef_search =
      mysql_read_single_value("SELECT @@innodb_hnsw_ef_search", thd);
  auto distance = mysql_read_single_value(
      "SELECT DISTANCE(TO_VECTOR('[1]'),TO_VECTOR('[1]'),'EUCLIDEAN')", thd);
  if (!ef_search.empty() && !distance.empty()) {
    g_vector_enabled = true;
    thd->ddl_logs << "Vector support enabled" << std::endl;
    return;
  }

  g_vector_probe_failed = true;
  /* an option given as 0 only turns its part off, which needs no support */
  for (auto o : vector_options()) {
    if (options->at(o)->cl && options->at(o)->getInt() != 0)
      throw std::runtime_error(
          "--" + std::string(options->at(o)->getName()) +
          " was given, but the server has no HNSW vector index support");
  }
  disable_vector(thd, "the server has no HNSW vector index support");
}
