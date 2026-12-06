/* server-level actions: tablespaces, encryption, undo, redo and server
 * variables */
#include "random_test_internal.hpp"

/* set mysqld_variable */
void set_mysqld_variable(Thd1 *thd) {
  static int total_probablity = sum_of_all_server_options();
  int rd = rand_int(total_probablity);
  for (auto &opt : *server_options) {
    if (rd <= opt->prob) {
      std::string sql = "SET ";
      sql += rand_int(3) == 0 ? " SESSION " : " GLOBAL ";
      sql += opt->name + "=" + opt->values.at(rand_int(opt->values.size() - 1));
      execute_sql(sql, thd);
    }
  }
}

/* alter tablespace set encryption */
void alter_tablespace_encryption(Thd1 *thd) {
  std::string tablespace;

  if ((rand_int(10) < 2 && server_version() >= 80000) ||
      g_tablespace.size() == 0) {
    tablespace = "mysql";
  } else if (g_tablespace.size() > 0) {
    tablespace = g_tablespace[rand_int(g_tablespace.size() - 1)];
  }

  if (tablespace.size() > 0) {
    std::string sql = "ALTER TABLESPACE " + tablespace + " ENCRYPTION ";
    sql += (rand_int(1) == 0 ? "'Y'" : "'N'");
    execute_sql(sql, thd);
  }
}

/* alter instance enable disable redo logging */
void alter_redo_logging(Thd1 *thd) {
  std::string sql = "ALTER INSTANCE ";
  sql += (rand_int(1) == 0 ? "DISABLE" : "ENABLE");
  sql += " INNODB REDO_LOG";
  execute_sql(sql, thd);
}

/* alter database set encryption */
void alter_database_encryption(Thd1 *thd) {
  std::string sql = "ALTER DATABASE test ENCRYPTION ";
  sql += (rand_int(1) == 0 ? "'Y'" : "'N'");
  execute_sql(sql, thd);
}

/* create,alter,drop undo tablespace */
void create_alter_drop_undo(Thd1 *thd) {
  auto x = rand_int(100);
  if (x < 20) {
    std::string name =
        g_undo_tablespace[rand_int(g_undo_tablespace.size() - 1)];
    std::string sql =
        "CREATE UNDO TABLESPACE " + name + " ADD DATAFILE '" + name + ".ibu'";
    execute_sql(sql, thd);
  }
  if (x < 40) {
    std::string sql = "DROP UNDO TABLESPACE " +
                      g_undo_tablespace[rand_int(g_undo_tablespace.size() - 1)];
    execute_sql(sql, thd);
  } else {
    std::string sql =
        "ALTER UNDO TABLESPACE " +
        g_undo_tablespace[rand_int(g_undo_tablespace.size() - 1)] + " SET ";
    sql += (rand_int(1) == 0 ? "ACTIVE" : "INACTIVE");
    execute_sql(sql, thd);
  }
}

/* alter tablespace rename */
void alter_tablespace_rename(Thd1 *thd) {
  if (g_tablespace.size() > 0) {
    auto tablespace = g_tablespace[rand_int(g_tablespace.size() - 1),
                                   1]; // don't pick innodb_system;
    std::string sql = "ALTER TABLESPACE " + tablespace;
    if (rand_int(1) == 0)
      sql += "_rename RENAME TO " + tablespace;
    else
      sql += " RENAME TO " + tablespace + "_rename";
    execute_sql(sql, thd);
  }
}

/* create new database and tablespace */
void create_database_tablespace(Thd1 *thd) {

  if (options->at(Option::USE_EXISTING_DATABASE)->getBool()) {
    /* keep database test and the objects created in it beforehand (e.g. by
    SQL_FILE). Step 1 and --prepare run on a fresh datadir, so test holds no
    pstress tables that would clash with the ones created below */
    execute_sql("CREATE DATABASE IF NOT EXISTS test", thd);
  } else {
    /* drop database test*/
    execute_sql("DROP DATABASE IF EXISTS test", thd);
    execute_sql("CREATE DATABASE test", thd); // todo encrypt database/schema
  }

  for (auto &tab : g_tablespace) {
    if (tab.compare("innodb_system") == 0)
      continue;

    std::string sql =
        "CREATE TABLESPACE " + tab + " ADD DATAFILE '" + tab + ".ibd' ";

    if (g_innodb_page_size <= INNODB_16K_PAGE_SIZE) {
      sql += " FILE_BLOCK_SIZE " + tab.substr(3, 3);
    }

    /* encrypt tablespace */
    if (!options->at(Option::NO_ENCRYPTION)->getBool()) {
      if (tab.substr(tab.size() - 2, 2).compare("_e") == 0)
        sql += " ENCRYPTION='Y'";
      else if (server_version() >= 80000)
        sql += " ENCRYPTION='N'";
    }

    /* first try to rename tablespace back */
    if (server_version() >= 80000)
      execute_sql("ALTER TABLESPACE " + tab + "_rename rename to " + tab, thd);

    execute_sql("DROP TABLESPACE " + tab, thd);

    if (!execute_sql(sql, thd))
      throw std::runtime_error("error in " + sql);
  }

  if (server_version() >= 80000) {
    for (auto &name : g_undo_tablespace) {
      std::string sql =
          "CREATE UNDO TABLESPACE " + name + " ADD DATAFILE '" + name + ".ibu'";
      execute_sql(sql, thd);
    }
  }
}
