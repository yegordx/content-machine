-- A test database next to the working one: <POSTGRES_DB>_test. Runs once, when the volume is created.
SELECT format('CREATE DATABASE %I', current_database() || '_test') \gexec
