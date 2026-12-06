/* execution of SQL and reading of results */
#include "random_test_internal.hpp"

static MYSQL_ROW mysql_fetch_row_safe(Thd1 *thd) {
  if (!thd->result) {
    thd->thread_log << "mysql_fetch_row called with nullptr arg!";
    return nullptr;
  }
  return mysql_fetch_row(thd->result.get());
}

static bool mysql_num_fields_safe(Thd1 *thd, unsigned int req) {
  if (!thd->result) {
    thd->thread_log << "mysql_num_fields called with nullptr arg!";
    return 0;
  }
  auto num_fields = mysql_num_fields(thd->result.get());
  auto ret = req <= num_fields;
  if (!ret) {
    thd->thread_log << "Expected at least " << req << " fields but only "
                    << num_fields << " exist";
  }
  return ret;
}

/* run check table */
bool get_check_result(const std::string &sql, Thd1 *thd) {

  execute_sql(sql, thd);
  auto row = mysql_fetch_row_safe(thd);
  if (row && mysql_num_fields_safe(thd, 4) && strcmp(row[3], "OK") != 0) {
    thd->thread_log << "Error: " << row[0] << " " << row[1] << " " << row[2]
                    << " " << row[3] << std::endl;
    return false;
  }

  return true;
}

std::string mysql_read_single_value(const std::string &sql, Thd1 *thd) {
  std::string query_result = "";

  /* on error thd->result still holds the result of an earlier query */
  if (!execute_sql(sql, thd))
    return query_result;
  auto row = mysql_fetch_row_safe(thd);
  /* A row containing SQL NULL has a nullptr field, even when the row exists. */
  if (row && mysql_num_fields_safe(thd, 1) && row[0] != nullptr)
    query_result = row[0];

  return query_result;
}

bool execute_sql(const std::string &sql, Thd1 *thd) {
  thd->action_executed_sql = true;
  auto query = sql.c_str();
  static auto log_all = opt_bool(LOG_ALL_QUERIES);
  static auto log_failed = opt_bool(LOG_FAILED_QUERIES);
  static auto log_success = opt_bool(LOG_SUCCEDED_QUERIES);
  static auto log_query_duration = opt_bool(LOG_QUERY_DURATION);
  static auto log_client_output = opt_bool(LOG_CLIENT_OUTPUT);
  static auto log_query_numbers = opt_bool(LOG_QUERY_NUMBERS);
  std::chrono::system_clock::time_point begin, end;

  if (log_query_duration) {
    begin = std::chrono::system_clock::now();
  }

  auto res = mysql_real_query(thd->conn, query, strlen(query));

  if (log_query_duration) {
    end = std::chrono::system_clock::now();

    /* elpased time in micro-seconds */
    auto te_start = std::chrono::duration_cast<std::chrono::microseconds>(
        begin - start_time);
    auto te_query =
        std::chrono::duration_cast<std::chrono::microseconds>(end - begin);
    auto in_time_t = std::chrono::system_clock::to_time_t(begin);

    std::stringstream ss;
    ss << std::put_time(std::localtime(&in_time_t), "%Y-%m-%dT%X");

    thd->thread_log << ss.str() << " " << te_start.count() << "=>"
                    << te_query.count() << "ms ";
  }
  thd->performed_queries_total++;

  if (res != 0) { // query failed
    thd->failed_queries_total++;
    thd->max_con_fail_count++;
    if (log_all || log_failed) {
      thd->thread_log << " F " << sql << std::endl;
      thd->thread_log << "Error " << mysql_error(thd->conn) << std::endl;
    }
    if (mysql_errno(thd->conn) == CR_SERVER_GONE_ERROR ||
        mysql_errno(thd->conn) == CR_SERVER_LOST) {
      thd->thread_log << "server gone, while processing " + sql << std::endl;
      run_query_failed = true;
    }
  } else {
    thd->max_con_fail_count = 0;
    thd->success = true;
    auto result = mysql_store_result(thd->conn);
    thd->result = std::shared_ptr<MYSQL_RES>(result, [](MYSQL_RES *r) {
      if (r)
        mysql_free_result(r);
    });

    if (log_client_output) {
      if (thd->result != nullptr) {
        unsigned int i, num_fields;

        num_fields = mysql_num_fields(thd->result.get());
        while (auto row = mysql_fetch_row_safe(thd)) {
          for (i = 0; i < num_fields; i++) {
            if (row[i]) {
              if (strlen(row[i]) == 0) {
                thd->client_log << "EMPTY"
                                << "#";
              } else {
                thd->client_log << row[i] << "#";
              }
            } else {
              thd->client_log << "#NO DATA"
                              << "#";
            }
          }
          if (log_query_numbers) {
            thd->client_log << ++thd->query_number;
          }
          thd->client_log << '\n';
        }
      }
    }

    /* log successful query */
    if (log_all || log_success) {
      thd->thread_log << " S " << sql;
      int number;
      if (thd->result == nullptr)
        number = mysql_affected_rows(thd->conn);
      else
        number = mysql_num_rows(thd->result.get());
      thd->thread_log << " rows:" << number << std::endl;
    }
  }

  if (thd->ddl_query) {
    ddl_logs_write.lock();
    thd->ddl_logs << thd->thread_id << " " << sql << " "
                  << mysql_error(thd->conn) << std::endl;
    ddl_logs_write.unlock();
  }

  return (res == 0 ? 1 : 0);
}
