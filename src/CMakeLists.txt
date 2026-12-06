IF (MYSQL_FOUND)
  SET (BINARY_NAME "pstress")
  ADD_SUBDIRECTORY(third_party)
  INCLUDE_DIRECTORIES(third_party/inih++/include third_party/rapidjson/include)
  IF (MARIADB)
    INCLUDE_DIRECTORIES( ${MYSQL_INCLUDE_DIR} ${MYSQL_INCLUDE_DIR}/.. )
  ELSE()
    INCLUDE_DIRECTORIES( ${MYSQL_INCLUDE_DIR} )
  ENDIF(MARIADB)
  ADD_EXECUTABLE(${BINARY_NAME}-${PSTRESS_EXT} pstress.cpp help.cpp node.cpp thread.cpp
                 random_test.cpp random.cpp server_caps.cpp option_weights.cpp
                 executor.cpp column.cpp index.cpp table.cpp table_load.cpp
                 table_ddl.cpp table_dml.cpp server_actions.cpp grammar.cpp
                 vector_actions.cpp metadata.cpp)
  TARGET_LINK_LIBRARIES( ${BINARY_NAME}-${PSTRESS_EXT} ${MYSQL_LIBRARY} ${OTHER_LIBS} inih++)
  FILE(COPY
         grammar.sql
         DESTINATION .)
  INSTALL(FILES grammar.sql DESTINATION bin)
  INSTALL(TARGETS ${BINARY_NAME}-${PSTRESS_EXT} DESTINATION bin)
ENDIF(MYSQL_FOUND)
SET( CMAKE_EXPORT_COMPILE_COMMANDS ON )
