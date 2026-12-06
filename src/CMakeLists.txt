IF (MYSQL_FOUND)
  SET (BINARY_NAME "pstress")
  ADD_SUBDIRECTORY(third_party)
  INCLUDE_DIRECTORIES(third_party/inih++/include third_party/rapidjson/include)
  IF (MARIADB)
    INCLUDE_DIRECTORIES( ${MYSQL_INCLUDE_DIR} ${MYSQL_INCLUDE_DIR}/.. )
  ELSE()
    INCLUDE_DIRECTORIES( ${MYSQL_INCLUDE_DIR} )
  ENDIF(MARIADB)
  # run engine, schema model and workload actions; their sources include
  # headers from this directory
  INCLUDE_DIRECTORIES(${CMAKE_CURRENT_SOURCE_DIR})
  ADD_EXECUTABLE(${BINARY_NAME}-${PSTRESS_EXT} pstress.cpp help.cpp node.cpp thread.cpp
                 runner/random_test.cpp runner/random.cpp runner/executor.cpp
                 runner/server_caps.cpp runner/option_weights.cpp
                 model/table.cpp model/column.cpp model/index.cpp model/metadata.cpp
                 actions/table_load.cpp actions/table_ddl.cpp actions/table_dml.cpp
                 actions/server_actions.cpp actions/vector_actions.cpp
                 actions/grammar.cpp)
  TARGET_LINK_LIBRARIES( ${BINARY_NAME}-${PSTRESS_EXT} ${MYSQL_LIBRARY} ${OTHER_LIBS} inih++)
  FILE(COPY
         grammar.sql
         DESTINATION .)
  INSTALL(FILES grammar.sql DESTINATION bin)
  INSTALL(TARGETS ${BINARY_NAME}-${PSTRESS_EXT} DESTINATION bin)
ENDIF(MYSQL_FOUND)
SET( CMAKE_EXPORT_COMPILE_COMMANDS ON )
