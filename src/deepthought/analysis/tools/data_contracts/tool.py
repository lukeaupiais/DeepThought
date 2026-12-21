"""DataContractTool: database tables and the code that maps and accesses them.

Tables come from SQL ``CREATE TABLE`` statements and JPA entity mappings, and
Spring Data repositories read and write their entities' tables (see
``deepthought.analysis.tools.data_contracts.tables``). Each table is a DbTable
node, a Contract like an HTTP route: writers affect readers the way publishers
affect consumers. Entities and repositories are the tree-sitter declarations of
the same files, with the same identities, so a revision that also contains
tree-sitter output joins them.
"""

from hashlib import sha256
from collections import Counter, defaultdict
from dataclasses import replace
import importlib.util
import json
import os
import functools
import posixpath
from pathlib import Path
import re
import time

from deepthought._version import __version__
from deepthought.analysis.adapters.languages.go import facts as gofacts
from . import document_stores
from deepthought.analysis.adapters.languages.typescript import modules as ts_modules
from deepthought.analysis.engine.reuse.file_facts import keep_file_facts
from deepthought.analysis.engine import grammar_gaps
from deepthought.analysis.adapters.frameworks.gorm.naming import (
    NOT_SELECTED as GORM_NOT_SELECTED,
)
from deepthought.analysis.adapters.frameworks.gorm.naming import lookup as gorm_lookup
from deepthought.analysis.adapters.frameworks.sqlc.models import (
    find_configs as find_sqlc_configs,
)
from deepthought.analysis.adapters.frameworks.sqlc.models import (
    match_models as match_sqlc_models,
)
from deepthought.analysis.adapters.frameworks.sqlc.models import (
    model_structs as sqlc_model_structs,
)
from deepthought.analysis.adapters.frameworks.sqlc.models import (
    read_config as read_sqlc_config,
)
from deepthought.analysis.adapters.frameworks.gorm.naming import (
    table_names as gorm_table_names,
)
from deepthought.analysis.adapters.frameworks.django.data_contracts import (
    column_names as django_column_names,
)
from deepthought.analysis.adapters.frameworks.typeorm.naming import (
    column_names as typeorm_column_names,
)
from deepthought.analysis.adapters.frameworks.typeorm.naming import (
    project_strategy as typeorm_project_strategy,
)
from .name_texts import Family as name_texts_family
from deepthought.analysis.adapters.frameworks.typeorm.naming import (
    table_names as typeorm_table_names,
)
from ..components.manifests import PACKAGE_KINDS, scan_components
from deepthought.common.walk import SKIPPED_DIRECTORIES, kept_directories
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from .tables import (
    Ddl,
    ForeignKeyDrop,
    TableRename,
    unprefixed,
    GoType,
    _of_file,
    _owner_at,
    forget_definitions,
    _descendants,
    DJANGO_FOREIGN_KEYS,
    DJANGO_NO_COLUMN,
    django_chain,
    django_columns,
    PRISMA_INPUT_KINDS,
    prisma_columns,
    extract_typeorm_classes,
    typeorm_key_access,
    TYPEORM_METHOD_SYMBOL,
    _TYPEORM_BUILDER_START,
    OverridingReferences,
    typeorm_columns as typeorm_call_columns,
    prisma_assignments,
    prisma_input_columns,
    prisma_typed_inputs,
    drizzle_helper_name,
    drizzle_spread_columns,
    statement_columns,
    statement_outputs,
    statement_row,
    script_row_types,
    python_row_classes,
    python_class_fields,
    PSYCOPG_CLASS_ROW_SYMBOL,
    script_type_fields,
    statement_tables,
    app_config_label,
    alembic_order,
    extract_alembic,
    extract_ddl,
    drizzle_foreign_keys,
    extract_column_changes,
    extract_schema_changes,
    extract_foreign_keys,
    is_rollback_migration,
    migration_set,
    replay_foreign_keys,
    replay_tables,
    parallel_migration_folders,
    extract_entity_manager,
    extract_go_sql,
    go_row_scans,
    go_sql_from_facts,
    GO_NAMED_ROW_METHODS,
    go_builder_statements,
    go_code_migrations,
    go_named_fields,
    go_query_builder_from_facts,
    GORM_MODULES,
    XORM_MODULES,
    XORM_READS,
    XORM_WRITES,
    GORM_CHAIN_READS,
    GORM_CHAIN_WRITES,
    GORM_READ_WRITES,
    TYPEORM_TARGET_SYMBOL,
    _builder_table,
    GoTableName,
    extract_gorm,
    gorm_column_naming,
    django_app,
    django_historical_model,
    extract_django,
    extract_drizzle,
    resolve_script_module,
    resolve_script_alias,
    read_tsconfig_paths,
    extract_java,
    extract_java_sql,
    extract_mybatis_xml,
    extract_sql_queries,
    extract_query_loaders,
    extract_go_query_field_uses,
    go_query_fields,
    extract_query_library_calls,
    loaded_queries,
    python_module,
    extract_prisma_client,
    extract_python_sql,
    extract_script_sql,
    extract_sql_text,
    extract_ruby_models,
    extract_php_eloquent,
    resolve_eloquent,
    RAILS_ENGLISH,
    apply_rails_inflections,
    extract_sqlalchemy,
    SESSION_METHOD_SYMBOL,
    annotated_classes,
    sqlmodel_default_mappings,
    SA_EAGER_LAZY,
    extract_typeorm,
    extract_typeorm_calls,
    typeorm_builder,
    typeorm_call_entities,
    _TYPEORM_READS,
    _TYPEORM_ROW_METHODS,
    _TYPEORM_WRITES,
    extract_sequelize,
    extract_mongodb_collections,
    extract_knex,
    extract_objection_classes,
    extract_tortoise,
    extract_peewee,
    peewee_table_name,
    bun_model,
    BUN_MODULE,
    BUN_QUERIES,
    beego_column_expression,
    beego_columns,
    beego_snake,
    BEEGO_COLUMN_READS,
    BEEGO_MODEL_CALLS,
    BEEGO_ORM_MODULES,
    BEEGO_SET_WRITES,
    extract_beego_registrations,
    go_held_values,
    extract_ent_type,
    extract_ent_predicates,
    ENT_GENERATED,
    ENT_READ_BUILDERS,
    ENT_WRITE_BUILDERS,
    ENT_RUNS,
    extract_mikro_orm,
    mikro_orm_table_name,
    mikro_orm_column_name,
    MIKRO_ORM_MONGO,
    MIKRO_ORM_PACKAGES,
    _knex_mapped,
    extract_knex_schema,
    knex_identifier_mapper,
    kysely_identifier_mapper,
    extract_kysely_schema,
    knex_schema_ddl,
    extract_kysely,
    imports_kysely,
    KYSELY_METHODS,
    KYSELY_MODULE,
    script_string_constants,
    KNEX_MODULES,
    _MONGODB_MODULES as MONGODB_MODULES,
    extract_mongoose,
    extract_php_doctrine,
    doctrine_xml,
    doctrine_strategies,
    resolve_doctrine,
    mongoose_majors,
    resolve_mongoose,
    resolve_workspace_module,
    workspace_links,
    read_package_entries,
    read_tsconfig_out,
    resolve_sequelize,
    merge_sequelize_defines,
    sequelize_define_options,
    UNKNOWN as SEQUELIZE_UNKNOWN,
    prisma_accessor,
    table_key,
    resolve_active_record,
    resolve_django,
    resolve_ruby_constant,
    ruby_namespaces,
)
from ..tree_sitter.calls import name_bindings
from deepthought.analysis.engine.orchestrator import (
    DEFAULT_MAX_FILES,
    analyze_repository,
)
from deepthought.analysis.adapters.frameworks.prisma.schema import (
    SchemaRead,
    read_schemas,
)
from ..scip.calls import ScipReferences
from ..components import deploy_facts
from ..components.deployments import compose_databases, compose_init_scripts
from deepthought.analysis.adapters.frameworks.spring.web import (
    SpringConfig,
    _module_root,
    java_constants,
)
from ..tree_sitter.syntax import make_parser, parse_source, script_source
from deepthought.core.tools.base import AnalysisTool, ToolCapability, ToolMetadata
from ..components.tool import _nearest_packages
from deepthought.core.tools.contracts import (
    NodeData,
    RelationshipData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from deepthought.core.tools.evidence import EvidenceRule, register_rule
from deepthought.core.tools.registry import register_tool

CONTAINS_RULE = register_rule(
    EvidenceRule(
        "data-contracts.repository-contains-sql",
        "resolved",
        "The repository has this SQL file (or Prisma schema) at this path.",
    )
)
DDL_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sql-column",
        "resolved",
        "sqlglot parses the CREATE TABLE statement that declares this column, "
        "or the ALTER TABLE ... ADD or RENAME COLUMN (MySQL CHANGE) that gives "
        "it this name, and every ALTER TABLE of the table's migration set, "
        "replayed in order: a column a later statement drops or renames is "
        "left out.",
    )
)

TABLE_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.table-has-column",
        "resolved",
        "The column belongs to the table in the replayed schema (see "
        "data-contracts.sql-column).",
    )
)

ALEMBIC_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.alembic-create-table",
        "resolved",
        "An Alembic revision's upgrade() (or a function of its module that "
        "upgrade() calls) runs op.create_table for this table, with its "
        "Column arguments as the columns, or op.rename_table giving an "
        "earlier table this name. The revisions of one versions folder are "
        "replayed in the order their down_revision ids chain them, with "
        "op.drop_table, op.rename_table, op.add_column, op.drop_column and "
        "op.alter_column(new_column_name=...): a table a later revision drops "
        "is left out. downgrade() is not read.",
    )
)
ALEMBIC_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.alembic-column",
        "resolved",
        "An Alembic revision declares this column: a Column argument of "
        "op.create_table, op.add_column, or op.alter_column's "
        "new_column_name, with every later revision of the folder replayed.",
    )
)

GO_CODE_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.go-code-create-table",
        "resolved",
        "Go code runs a CREATE TABLE statement for this table (or the ALTER "
        "TABLE ... RENAME TO giving an earlier table this name): the go/types "
        "type checker resolves a call of the go-sql-types list and gofacts "
        "computes its SQL text, which sqlglot reads as a SQL file's. The "
        "schema statements of one directory's files are replayed as a "
        "migration set, in file order and in the order the calls are "
        "written, so a table a later call drops or renames is left out.",
    )
)
GO_CODE_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.go-code-column",
        "resolved",
        "A schema statement Go code runs declares this column (CREATE TABLE "
        "or ALTER TABLE ... ADD / RENAME COLUMN), with every later statement "
        "of the directory replayed (see go-code-create-table).",
    )
)
KNEX_SCHEMA_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.knex-schema-table",
        "pattern_matched",
        "Knex schema builder migrations (schema.createTable, alterTable or "
        "table, dropTable, renameTable outside a migration's down) of the "
        "directory, written out as SQL and replayed in file order, leave this "
        "table.",
    )
)
KNEX_SCHEMA_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.knex-schema-column",
        "pattern_matched",
        "A column type method (t.string('c'), t.integer('c'), t.timestamps() "
        "and the others) on the table of a Knex schema builder migration adds "
        "this column, as the directory's migrations replay it (see "
        "knex-schema-table).",
    )
)
KYSELY_SCHEMA_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.kysely-schema-table",
        "pattern_matched",
        "Kysely schema builder migrations (schema.createTable, alterTable with "
        "renameTo, dropTable, outside a migration's down) of the directory, "
        "in a file importing kysely, written out as SQL and replayed in file "
        "order, leave this table.",
    )
)
KYSELY_SCHEMA_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.kysely-schema-column",
        "pattern_matched",
        "addColumn('c', ...) on a Kysely createTable or alterTable chain adds "
        "this column, less dropColumn and renamed by renameColumn, as the "
        "directory's migrations replay it (see kysely-schema-table).",
    )
)
CODE_SQL_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.code-create-table",
        "resolved",
        "SQL text the code runs (read where its queries are read) has a CREATE "
        "TABLE statement for this table (temporary tables excluded): code "
        "that makes its own tables declares them. A name after a prefix the "
        "code does not fix (a configured table prefix) declares the table by "
        "the name written.",
    )
)
CODE_SQL_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.code-column",
        "resolved",
        "A CREATE TABLE statement in SQL text the code runs declares this "
        "column (see code-create-table).",
    )
)
# Tables built by code, declared in a source file the code tools read.
CODE_TABLE_RULES = {
    "alembic": (ALEMBIC_TABLE_RULE, ALEMBIC_COLUMN_RULE),
    "go-code": (GO_CODE_TABLE_RULE, GO_CODE_COLUMN_RULE),
    "code-sql": (CODE_SQL_TABLE_RULE, CODE_SQL_COLUMN_RULE),
    "knex-schema": (KNEX_SCHEMA_TABLE_RULE, KNEX_SCHEMA_COLUMN_RULE),
    "kysely-schema": (KYSELY_SCHEMA_TABLE_RULE, KYSELY_SCHEMA_COLUMN_RULE),
}

DDL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sql-create-table",
        "resolved",
        "The SQL file has a CREATE TABLE statement for this table (temporary "
        "tables excluded), or the ALTER TABLE ... RENAME TO that gives an "
        "earlier table this name; a table a later file of the same migration "
        "set drops or renames, or that only a rollback (down) migration "
        "creates, is left out. Tables are told apart by their case-insensitive "
        "name without schema and their namespace: the module's "
        "spring.datasource.url when its Spring configuration fixes one "
        "persistent database, else the one database that the Compose "
        "services building the file's deepest build context name in "
        "connection URLs, else the nearest package.",
    )
)
SQL_FOREIGN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sql-foreign-key",
        "resolved",
        "A SQL file's CREATE TABLE or ALTER TABLE statement, parsed by "
        "sqlglot, declares a foreign key of this table (a column's "
        "REFERENCES constraint or a FOREIGN KEY constraint) to the referenced "
        "table. Tables are told apart as data-contracts.sql-create-table "
        "tells them apart.",
    )
)
DRIZZLE_FOREIGN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.drizzle-foreign-key",
        "resolved",
        "drizzle-kit's snapshot of the schema after the last migration of a "
        "migrations folder (the last entry of meta/_journal.json) holds a "
        "foreign key of this table to the referenced table. The folder's "
        "SQL migrations are not read for keys, so a key a later migration "
        "drops, or one added inside a DO block, follows the snapshot. When "
        "that snapshot cannot be read, the migrations are read as any SQL "
        "file (data-contracts.sql-foreign-key) and a drizzle_snapshot_unread "
        "warning says so.",
    )
)
CODE_FOREIGN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.code-foreign-key",
        "resolved",
        "A table the code builds declares a foreign key of this table to "
        'the referenced table: a Column(..., ForeignKey("t.c")) or '
        "ForeignKeyConstraint of an Alembic create_table, or its "
        "create_foreign_key; a REFERENCES or FOREIGN KEY constraint, parsed "
        "by sqlglot, in schema statements Go code runs "
        "(data-contracts.go-code-create-table) or in a CREATE TABLE in SQL "
        "text the code runs (data-contracts.code-create-table). Keys are "
        "replayed with the drops after them as SQL migrations' are "
        "(Alembic drop_constraint and drop_table, Go's DROP statements).",
    )
)
PRISMA_FOREIGN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.prisma-foreign-key",
        "resolved",
        "Prisma's own schema engine reads a relation field with fields and "
        "references (@relation(fields: [...], references: [...])) on this "
        "table's model: the model's table holds a foreign key to the related "
        "model's table. Implicit many-to-many join tables are not read.",
    )
)
POSSIBLY_SHARED_RULE = register_rule(
    EvidenceRule(
        "data-contracts.possibly-shared-table",
        "name_matched",
        "A package uses a table of this name without declaring it (no "
        "CREATE TABLE, migration, schema model or table definition of its "
        "own) and nothing resolves it to a declaration around it, while "
        "other packages use or declare a table of the same name: they may "
        "be one table of a shared database (created in another repository, "
        "by operators, or by the repository's one declaration of it). Only "
        "the name links them; a datasource URL or Compose database that "
        "tells two databases apart is not contradicted, as each keeps its "
        "own table node. Both directions link each table to the possibly "
        "shared one.",
    )
)
TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.jpa-table-annotation",
        "pattern_matched",
        "The class is a JPA @Entity (jakarta or javax.persistence) whose "
        "@Table names this table; a naming strategy that rewrites explicit "
        "names is not read.",
    )
)
DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.jpa-default-table-name",
        "name_matched",
        "The class is a JPA @Entity without a @Table name, and this table's "
        "name is the entity name in Spring Boot's default physical naming "
        "(CamelCaseToUnderscoresNamingStrategy). Another naming strategy "
        "gives another name.",
    )
)
JOIN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.jpa-join-table",
        "pattern_matched",
        "A field or getter of the JPA @Entity carries @JoinTable or "
        "@CollectionTable (jakarta or javax.persistence) naming this table, "
        "which holds the entity's association or element collection.",
    )
)
REPOSITORY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.spring-data-repository",
        "pattern_matched",
        "The interface extends a Spring Data CRUD (READS and WRITES) or "
        "paging-and-sorting (READS) repository whose entity type argument is "
        "the JPA entity mapped to this table. Which inherited methods are "
        "called is not checked.",
    )
)


LARAVEL_MIGRATION_RULE = register_rule(
    EvidenceRule(
        "data-contracts.laravel-migration-table",
        "pattern_matched",
        "The PHP file calls Laravel's Schema::create with this literal table "
        "name, or Schema::rename with it as the new name.",
    )
)
ELOQUENT_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.eloquent-table-name",
        "pattern_matched",
        "The class is an Eloquent model (its superclass chain reaches "
        "Illuminate's Model, Authenticatable or a pivot through classes of "
        "the repository, names resolved through namespaces and use "
        "statements) whose own $table, or the nearest inherited one, is "
        "this literal.",
    )
)
ELOQUENT_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.eloquent-default-table-name",
        "name_matched",
        "The class is a concrete Eloquent model without $table, and this "
        "table is Laravel's default getTable(): Str::snake of "
        "Str::pluralStudly of the class name, the last word pluralized by "
        "doctrine/inflector 2.0's English rules (UserProfile is "
        "user_profiles).",
    )
)
ELOQUENT_CALL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.eloquent-call",
        "pattern_matched",
        "The code calls a query or persistence method statically on an "
        "Eloquent model (Model::where, ::find, ::create, ...): it reads, and "
        "it writes when the call or the chain after it creates, updates or "
        "deletes. Instance methods ($model->save()) and relations are not "
        "read.",
    )
)
LARAVEL_DB_RULE = register_rule(
    EvidenceRule(
        "data-contracts.laravel-db-table",
        "pattern_matched",
        "The code calls DB::table with this literal table: it reads, and it "
        "writes when the chain inserts, updates, upserts or deletes.",
    )
)
DRIZZLE_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.drizzle-table",
        "pattern_matched",
        "A variable holds a Drizzle table: pgTable, mysqlTable, sqliteTable "
        "or singlestoreTable imported from drizzle-orm's core module, a "
        "schema's .table, or a *TableCreator whose function wraps the name "
        "in fixed text, called with this literal name.",
    )
)
DRIZZLE_QUERY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.drizzle-query",
        "pattern_matched",
        "A query-builder call names the variable of a Drizzle table: from "
        "and the joins read, insert, update and delete write; "
        "db.query.<name>.findMany/findFirst reads. The variable is found "
        "through the file's declarations and its imports (relative, "
        "tsconfig paths aliases and workspace packages), re-exports and "
        "export * included; an import it cannot follow to its end or a "
        "query key resolves to the one table variable of that name in the "
        "caller's namespace, else in the repository. The receiver is not checked to be a "
        "Drizzle database.",
    )
)
DRIZZLE_COLUMN_READ_RULE = register_rule(
    EvidenceRule(
        "data-contracts.drizzle-scip-column-read",
        "resolved",
        "A scip-typescript index resolves a property access (users.email, "
        "or a selected row's email) to the property of a Drizzle table's "
        "columns object, and that property's column (its builder's name "
        "argument, else its key) is a column of the table "
        "(data-contracts.sql-column).",
    )
)
DRIZZLE_UNTYPED_READ_RULE = register_rule(
    EvidenceRule(
        "data-contracts.drizzle-untyped-table-read",
        "resolved",
        "A scip-typescript index resolves the object of a property access to "
        "a Drizzle table variable but the property to nothing (the checker "
        "could not type the table: one whose columns reference it is typed "
        "any), and the property's name is a key of that table's columns "
        "object: the read is of that key's column.",
    )
)
DRIZZLE_COLUMN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.drizzle-column-key",
        "pattern_matched",
        "A key of the object a Drizzle insert's values, an update's set or "
        "onConflictDoUpdate's set writes, or of a relational query's "
        "columns reads, on a call data-contracts.drizzle-scip resolves to "
        "the table, names one of the table's column properties; Drizzle "
        "types those objects by the column keys, which the index does not "
        "record as references.",
    )
)
DRIZZLE_SCIP_RULE = register_rule(
    EvidenceRule(
        "data-contracts.drizzle-scip",
        "resolved",
        "A scip-typescript index resolves the called method to drizzle-orm's "
        "own query builder (from and the joins read, insert, update and "
        "delete write, a relational query's findMany/findFirst reads) and "
        "the written table name (the argument, the property of an imported "
        "object or the db.query key) to the variable that holds a Drizzle "
        "table (data-contracts.drizzle-table), through imports, re-exports "
        "and export * as the index follows them.",
    )
)
RAILS_SCHEMA_RULE = register_rule(
    EvidenceRule(
        "data-contracts.rails-schema-table",
        "resolved",
        "The Rails schema file (db/schema.rb or db/<name>_schema.rb) has a "
        "create_table call, or a Scenic create_view call, for this table.",
    )
)
RAILS_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.active-record-table-name",
        "pattern_matched",
        "The class is an ActiveRecord model (its superclass chain reaches "
        "ActiveRecord::Base through classes of the repository, found by Ruby "
        "constant lookup) whose own self.table_name, or its STI base "
        "class's, is this literal.",
    )
)
RAILS_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.active-record-default-table-name",
        "name_matched",
        "The class is a concrete ActiveRecord model without self.table_name, "
        "and this table is ActiveRecord's default name: the class name "
        "underscored and pluralized with ActiveSupport's English rules, "
        "prefixed with an enclosing module's table_name_prefix or with the "
        "singular table name of an enclosing model; an STI subclass shares "
        "its base class's table. Models with naming settings or under an "
        "application-wide naming configuration are left out.",
    )
)
RAILS_ACCESS_RULE = register_rule(
    EvidenceRule(
        "data-contracts.active-record-call",
        "pattern_matched",
        "The code calls a query method (where, find, pluck, ...) or a "
        "persistence method (create, update_all, destroy_all, ...) on a "
        "constant that Ruby's lexical lookup resolves to an ActiveRecord "
        "model of the repository. Instance methods and associations are not "
        "read.",
    )
)


SUPPORTED_LANGUAGES = (
    "go",
    "java",
    "javascript",
    "php",
    "python",
    "ruby",
    "typescript",
)
# Rails configuration that changes every default table name.
RAILS_NAMING_CONFIG = re.compile(
    rb"active_record\.(?:table_name_prefix|table_name_suffix|pluralize_table_names)"
    rb"\s*="
)
# JDBC URL markers of databases that live and die with one process.
IN_MEMORY = (":mem:", ":memory:", "jdbc:derby:memory")


DJANGO_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-db-table",
        "pattern_matched",
        "The class is a Django model (a django.db.models.Model base, directly "
        "or through models of the repository named by unique class name, or "
        "through a class of an installed package the SCIP index names, read "
        "in that release's source) "
        "whose own Meta sets db_table to this table.",
    )
)
DJANGO_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-default-table-name",
        "pattern_matched",
        "The class is a concrete Django model without Meta.db_table, and this "
        "table is Django's default name: the app label, an underscore and "
        "the class name in lower case. The app label is Meta.app_label, else "
        "the literal label of the app's AppConfig in apps.py, else the name "
        "of the package holding the models module.",
    )
)
DJANGO_M2M_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-many-to-many-table",
        "pattern_matched",
        "A ManyToManyField of the model (or of an abstract model it extends) "
        "without a through model: its db_table, else the model's table, an "
        "underscore and the field name, as Django names the join table.",
    )
)
DJANGO_ACCESS_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-scip-manager-call",
        "resolved",
        "The code calls Model.objects with a QuerySet method that reads "
        "(filter, get, all, count, ...) or writes (create, update, delete, "
        "bulk_create, ...) somewhere in the chain, and a scip-python index "
        "resolves the written Model to a Django model class. Instance save() "
        "and delete(), other managers and raw SQL are not read.",
    )
)
DJANGO_RELATION_LOAD_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-relation-load",
        "resolved",
        "A QuerySet linked by django-scip-manager-call (or its historical "
        "variant) that calls select_related or prefetch_related also reads "
        "the table of each model a named lookup path walks to (forward "
        "relations, and reverse ones by related_query_name, else related "
        "name), as Django documents; the models come from the project's "
        "own model fields. Prefetch objects and select_related() with no "
        "names are not read.",
    )
)
DJANGO_HISTORICAL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-historical-manager-call",
        "pattern_matched",
        "As django-scip-manager-call, but the scip-python index resolves the "
        'written Model to a variable assigned get_model("label", "Model") '
        "(a data migration's historical model): the model with that app label "
        "and class name.",
    )
)

SA_FOREIGN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-foreign-key",
        "resolved",
        "A column attribute of a SQLAlchemy or SQLModel mapped class whose "
        'Column or mapped_column takes ForeignKey("table.column") (or a '
        'SQLModel Field with foreign_key="table.column"): the class\'s table '
        "holds a foreign key to that table, as SQLAlchemy's documented string "
        "form names it. A key written as a class attribute "
        "(ForeignKey(User.id)) is not read.",
    )
)
DJANGO_FOREIGN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-foreign-key",
        "resolved",
        "A ForeignKey or OneToOneField of a Django model (or of an abstract "
        "model it extends) whose related model resolves to one model of the "
        "project: the model's table holds a foreign key to the related "
        "model's table, in the column Django's own Field.get_attname_column() "
        "gives (data-contracts.django-column), to the related model's "
        "primary key column.",
    )
)

GORM_FOREIGN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-foreign-key",
        "resolved",
        "A field of a GORM model struct whose type (or slice element type) "
        "is another model struct of the repository, related the way GORM's "
        "schema parser guesses a relation: has one or has many when the "
        "related struct has the foreign key field (the gorm tag's "
        "foreignKey, else the owner's type name followed by its primary "
        "field name, ID), else belongs to when the struct itself has it "
        "(foreignKey, else the field's name followed by ID). The table "
        "holding that field's column holds a foreign key to the other "
        "model's table, to its references column, else ID's column.",
    )
)


DJANGO_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-column",
        "resolved",
        "A field of a Django model (or of an abstract model it extends) "
        "assigned a Django field class: its column is the one Django's own "
        "Field.get_attname_column() gives, at the Django release the project "
        "declares (db_column, else the attname: author_id for a ForeignKey "
        "author); the implicit id of a model without a primary key. Declared "
        "for a table whose migrations give no columns.",
    )
)
DJANGO_COLUMN_ACCESS_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-scip-column-access",
        "resolved",
        "A scip-python index resolves an attribute access to a field of a "
        "Django model (data-contracts.django-column): an assignment to it "
        "writes the column, an augmented assignment reads and writes it, any "
        "other access reads it.",
    )
)
DJANGO_COLUMN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.django-column-key",
        "pattern_matched",
        "A lookup or field name of a Django query on a model the index "
        "resolves (data-contracts.django-scip-manager-call): keyword lookups "
        "of filter, exclude, get and the like and of Q(), field names of "
        "values, only, order_by and the like and of F() and aggregates read, "
        "followed through relations (author__name reads author_id and the "
        "author's name) and reverse relations (by related_query_name, else "
        "related_name, else the model name); keywords of update and create, "
        "defaults of get_or_create and a Model(...) constructor's keywords "
        "write, and get_or_create/update_or_create lookups read and write. Read "
        "against the model's fields, as scip-python does not resolve keyword "
        "lookups or field-name strings.",
    )
)
SA_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-column",
        "pattern_matched",
        "An attribute of a SQLAlchemy mapped class (or of a mixin or "
        "single-table base it inherits) assigned Column(...) or "
        "mapped_column(...), annotated Mapped[...] alone, or an annotated "
        "field of a SQLModel table: its column is the name written in the "
        "call, else the attribute's name (SQLAlchemy computes no column "
        "name). Declared for a table whose migrations give no columns.",
    )
)
SA_COLUMN_ACCESS_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-scip-column-access",
        "resolved",
        "A scip-python index resolves an attribute access to a column "
        "attribute of a mapped class (data-contracts.sqlalchemy-column): an "
        "assignment to it, or a dict key passed to values() or update(), "
        "writes the column; an augmented assignment reads and writes it; "
        "any other access reads it.",
    )
)
SA_COLUMN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-column-key",
        "pattern_matched",
        "A keyword or dict key of a query or statement on one mapped class "
        "the index resolves (filter_by reads; values() of insert or update "
        "and Query.update's dict write) or a keyword of a mapped class's "
        "default constructor (writes), read against the class's column "
        "attributes, as scip-python does not resolve keyword names.",
    )
)
SA_TABLENAME_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-tablename",
        "pattern_matched",
        "The class, in a module that imports SQLAlchemy (or Flask-SQLAlchemy "
        "or SQLModel), sets __tablename__ to this table as a plain string.",
    )
)
SA_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-table",
        "pattern_matched",
        "The code calls SQLAlchemy's Table (imported from sqlalchemy, or "
        "through an imported sqlalchemy module) with this table name as its "
        "first argument.",
    )
)
SA_CORE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-core-table",
        "pattern_matched",
        "A SQLAlchemy Core statement names the variable a Table of this "
        "table is assigned to: select, query or the variable's own select "
        "method (READS), insert, update or delete or its own insert, update "
        "or delete method (WRITES). No SCIP index covers the file; the "
        "variable is the one Table variable of the repository with that "
        "name, imported into or assigned in the file, and no mapped class "
        "has that name; or the statement names a self attribute its class "
        "assigns that one Table to (self.t = Table('t', ...)).",
    )
)
SA_CORE_SCIP_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-scip-core-table",
        "resolved",
        "A SQLAlchemy Core statement (select, query, select_from or the "
        "variable's own select method: READS; insert, update, delete or its "
        "own methods of those names: WRITES) names a variable that a SCIP "
        "index resolves to the assignment of a Table of this table.",
    )
)
PYPIKA_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.pypika-table",
        "pattern_matched",
        "A PyPika query names the variable a PyPika Table of this table is "
        "assigned to: Query.from_ or a join (READS; WRITES when the chain "
        "deletes), Query.into or Query.update (WRITES), on any of PyPika's "
        "Query classes. No SCIP index covers the file; the variable is the "
        "one table variable of the repository with that name, imported into "
        "or assigned in the file, and no mapped class has that name; or it "
        "is a self attribute its class assigns that one Table to.",
    )
)
PYPIKA_SCIP_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.pypika-scip-table",
        "resolved",
        "A PyPika query (Query.from_ or a join: READS, WRITES when the chain "
        "deletes; Query.into or Query.update: WRITES) names a variable that "
        "a SCIP index resolves to the assignment of a PyPika Table of this "
        "table.",
    )
)
SA_CORE_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-core-column",
        "pattern_matched",
        "A SQLAlchemy Table call on a MetaData declares this column as "
        "Column('name', ...) among its arguments.",
    )
)
CODE_TABLE_RULES["sqlalchemy-core"] = (SA_TABLE_RULE, SA_CORE_COLUMN_RULE)
BUILDER_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.builder-column",
        "pattern_matched",
        "The code names this column on a variable holding a query builder's "
        "table object: t.c.name, t.c['name'] or t.columns.name on a "
        "SQLAlchemy Table or table(), t.name or t.field('name') on a PyPika "
        "Table, or a keyword or dict key of values() on a statement on a "
        "SQLAlchemy table. WRITES_COLUMN for a key of values() and for the "
        "column PyPika's set() or columns() takes, else READS_COLUMN. No "
        "SCIP index covers the file; the variable is the one table variable "
        "of the repository with that name, imported into or assigned in the "
        "file, or a self attribute its class assigns one table to "
        "(self.t = Table('t', ...)). Only columns the table's declaration "
        "lists are linked.",
    )
)
BUILDER_COLUMN_SCIP_RULE = register_rule(
    EvidenceRule(
        "data-contracts.builder-scip-column",
        "resolved",
        "As data-contracts.builder-column, where a SCIP index resolves the "
        "variable to the assignment of the table object.",
    )
)
SA_QUERY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-session-query",
        "pattern_matched",
        "The code calls .query() with an argument naming (or an attribute "
        "of) the one SQLAlchemy mapped class of the repository with that "
        "class name; the receiver is not checked to be a Session.",
    )
)
SA_STATEMENT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-statement",
        "pattern_matched",
        "The code calls SQLAlchemy's select (READS) or insert, update or "
        "delete (WRITES) on the one mapped class of the repository with that "
        "class name.",
    )
)

SA_RELATION_LOAD_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-relation-load",
        "pattern_matched",
        "A reading query or statement on a mapped class, linked as by the "
        "SQLAlchemy query rules, also reads the table of each relationship "
        "it loads, as SQLAlchemy documents: those its class's relationship() "
        "(or SQLModel Relationship()) sets to load eagerly (lazy='joined', "
        "'selectin', 'subquery' or 'immediate'), those its options() name "
        "with joinedload, selectinload, subqueryload, immediateload or "
        "contains_eager (a chained option, or a dotted string, following a "
        "relationship of a relationship), and the eager relationships of "
        "each class so loaded. The related class is the one mapped class "
        "with the name the relationship's argument, else its annotation, "
        "gives.",
    )
)
SA_GENERIC_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlalchemy-generic-binding",
        "resolved",
        "A generic class takes a model as a value (an __init__ parameter "
        "annotated type[M] for its type parameter M), keeps it on self and "
        "queries it with SQLAlchemy's select (READS) or insert, update or "
        "delete (WRITES), or .query or .get; this class binds M to a mapped "
        "class by extending the generic class, directly or through generic "
        "bases (Users(Repo[UserOut, User])), or this function constructs it "
        "with the mapped class as that argument (Repo(session, User)), or "
        "this function calls a method on a value holding such a bound "
        "repository: the receiver followed through the functions, properties "
        "and variables returning or holding it to its construction, and "
        "through the constructor parameter of an object it was handed to "
        "into the field that object's methods call (bound_by value). The "
        "attribute, the parameter, the bases, the model and each name on the "
        "way resolved through a SCIP index; a method the index cannot type "
        "is looked up on the class the value flow found. An instance of the "
        "held model written to (session.add, delete or merge, an attribute "
        "set on it, setattr, or a method setting its own attributes) is a "
        "WRITES wherever it came from: made from the model, fetched by a "
        "query of it, returned by a method of the class doing either (its "
        "returns or a return type of M), a parameter typed M, or a loop over "
        "these; a method the index cannot type on such an instance is looked "
        "up on M's bound and the classes extending it.",
    )
)

FSA_MODEL_QUERY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.flask-sqlalchemy-model-query",
        "pattern_matched",
        "The code reads Flask-SQLAlchemy's Model.query on (an attribute of) "
        "the one SQLAlchemy mapped class of the repository with that name.",
    )
)
SQLMODEL_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlmodel-default-table",
        "pattern_matched",
        "The class sets table=True, inherits from sqlmodel.SQLModel (its "
        "bases followed through a SCIP index, or by name in the same file) "
        "and sets no __tablename__: SQLModel names its table by the class "
        "name lowercased.",
    )
)
SA_NAME_RULES = {
    "query": SA_QUERY_RULE,
    "statement": SA_STATEMENT_RULE,
    "model_query": FSA_MODEL_QUERY_RULE,
}
SA_SCIP_RULES = {
    how: register_rule(
        EvidenceRule(f"data-contracts.sqlalchemy-scip-{name}", "resolved", text)
    )
    for how, name, text in (
        (
            "query",
            "query",
            "The code calls .query() with an argument whose name a SCIP index "
            "resolves to a SQLAlchemy mapped class; the receiver is not "
            "checked to be a Session.",
        ),
        (
            "statement",
            "statement",
            "The code calls SQLAlchemy's select (READS) or insert, update or "
            "delete (WRITES) on a name a SCIP index resolves to a mapped class.",
        ),
        (
            "model_query",
            "model-query",
            "The code reads .query on a name a SCIP index resolves to a "
            "mapped class (Flask-SQLAlchemy's Model.query).",
        ),
        (
            "instance",
            "instance",
            "A scip-python index resolves the called method to SQLAlchemy's "
            "Session (or AsyncSession, scoped_session) add, delete or merge "
            "(WRITES) or refresh (READS), and documents the type it infers "
            "for the variable passed as a mapped class.",
        ),
        (
            "get",
            "get",
            "The code calls .get() or .select_from() with a first argument "
            "whose name a SCIP index resolves to a mapped class "
            "(Session.get(Model, key)); the receiver is not checked.",
        ),
    )
}

KYSELY_SCIP_RULE = register_rule(
    EvidenceRule(
        "data-contracts.kysely-scip",
        "resolved",
        "A scip-typescript index resolves the called method to Kysely's own "
        "selectFrom, a join, insertInto, replaceInto, updateTable, "
        "deleteFrom or mergeInto (selectFrom and joins READ, the others "
        "WRITE), and its first argument is this table as a string literal "
        "(alias dropped) or an array of them; names the statement declares "
        "with with()/withRecursive() are left out.",
    )
)
SQL_RULES = {
    how: register_rule(EvidenceRule(f"data-contracts.{how}", "pattern_matched", text))
    for how, text in (
        (
            "spring-data-query",
            "The method has a Spring Data @Query whose text (JPQL, or SQL "
            "with nativeQuery = true) names this table after FROM, JOIN, "
            "INTO, UPDATE or DELETE FROM; JPQL entity names resolve to the "
            "one entity of the repository with that name.",
        ),
        (
            "jpa-query",
            "The code passes JPQL (createQuery) or SQL (createNativeQuery) "
            "naming this table or its entity, in a file importing "
            "jakarta.persistence or javax.persistence; the receiver is not "
            "checked to be an EntityManager.",
        ),
        (
            "jdbc-sql",
            "The code passes SQL naming this table to JdbcClient.sql or a "
            "JdbcTemplate query, update, batchUpdate or execute method, in a "
            "file importing org.springframework.jdbc; the receiver's type is "
            "not checked.",
        ),
        (
            "python-sql",
            "The code passes SQL naming this table (a literal, an f-string or "
            "a %/format template whose table names are fixed, or SQLAlchemy "
            "text()) to an execute, executemany, executescript, "
            "exec_driver_sql, fetch, fetchrow, fetchval or raw call, in a "
            "module importing a database driver, SQLAlchemy or django.db; "
            "the receiver's type is not checked.",
        ),
        (
            "script-sql",
            "The code passes SQL naming this table (string literals, template "
            "strings and + concatenation, the parts the code does not fix "
            "dropped, or pg's {text} config) to a query, execute, raw, "
            "prepare, exec, run, all, get, each or pg-promise query method, "
            "in a JavaScript or TypeScript file importing a Node SQL driver "
            "(pg, mysql, mysql2, mariadb, sqlite3, better-sqlite3, mssql, "
            "oracledb, ...) or knex; the receiver's type is not checked.",
        ),
        (
            "jpa-entity-manager",
            "The code calls persist, merge or remove (WRITES) on a variable or "
            "field declared as a jakarta or javax EntityManager, passing a "
            "parameter, local or field declared as this table's entity, or "
            "find or getReference (READS) with the entity's class literal.",
        ),
        (
            "go-sql",
            "The code passes SQL naming this table (string literals, joined "
            "with + to text the code does not fix) to a database/sql, sqlx, "
            "pgx, GORM (Raw, Exec) or bun query method, in a file importing "
            "one of those packages or a SQL driver; the receiver's type is "
            "not checked.",
        ),
        (
            "go-sql-types",
            "The Go type checker (go/types) resolves the call to a "
            "database/sql, sqlx, pgx, GORM (Raw, Exec) or bun query method, "
            "or to an interface method returning one of their types (sqlc's "
            "DBTX), or to an sqlx package function, and computes the SQL "
            "argument's text (constants, locals assigned once, + joins with "
            "text the code does not fix, or the statement a query builder "
            "built into that variable); the SQL names this table.",
        ),
        (
            "go-query-builder",
            "The Go type checker (go/types) resolves the call to a method or "
            "package function of a SQL query builder (squirrel, goqu, or a "
            "package with squirrel's API or a statement builder type: a "
            "method giving the SQL text and its bind arguments, and a "
            "table-naming clause method) naming a statement's table (From "
            "and the Join methods read it; Insert, Replace, Into, InsertInto, "
            "ReplaceInto, Update, Delete, DeleteFrom, a writing builder's "
            "Table and a delete builder's From write it; another Table reads "
            "it) and computes the argument's text (constants, locals, + "
            "joins); its first word, without schema or alias, is this table. "
            "The calls the type checker ties to one builder are one "
            "statement, written out as SQL for its columns: the select list, "
            "assignments and conditions their column clauses name.",
        ),
        (
            "mybatis-annotation",
            "The mapper method has a MyBatis @Select, @Insert, @Update or "
            "@Delete (org.apache.ibatis.annotations) whose SQL names this "
            "table; array strings are joined with spaces, a <script> value is "
            "read as mapper XML, #{} is a bind marker and ${} text the code "
            "does not fix.",
        ),
        (
            "sql-file-query",
            "A statement of a SQL file (SELECT, INSERT, UPDATE, DELETE, "
            "MERGE, WITH) names this table, as sqlglot reads it; in a file of "
            "named queries (aiosql, sqlc, HugSQL, PugSQL, yesql: a -- name: "
            "comment before each), the statement carries the name a query "
            "library gives code for it. It belongs to the SQL file.",
        ),
        (
            "query-library-call",
            "The code calls a method of an aiosql or PugSQL query object "
            "(aiosql.from_path, pugsql.module, assigned at module level and "
            "used in that module or imported from it) named after a query of "
            "the SQL files its path holds (hyphens as underscores, "
            "subdirectories as namespaces); the query names this table.",
        ),
        (
            "query-field",
            "The code reads a field of a Go struct whose fields name the "
            "repository's named queries in their tags (a query loader fills "
            "each field with the query its tag names; at least two fields "
            "name distinct queries); the index resolves the selector to that "
            "field, and the query names this table.",
        ),
        (
            "mybatis-mapper-xml",
            "A MyBatis mapper XML statement (<select>, <insert>, <update>, "
            "<delete>) names this table, with every dynamic branch kept and "
            "<sql> fragments included; it belongs to the method of the "
            "mapper interface named by the namespace and id, else to the XML "
            "file.",
        ),
        (
            "php-sql",
            "The code passes SQL naming this table (literals, heredocs, . "
            "joins, sprintf templates and local variables built from them, "
            "what they interpolate unfixed) to a PDO or mysqli query, prepare "
            "or exec method, a Doctrine DBAL execute or fetch method, a "
            "mysqli_* or pg_* query function, or Laravel's DB::select, "
            "DB::statement and the like; the receiver's type is not checked.",
        ),
        (
            "jdbc-insert-table",
            "The code calls withTableName with this table (SimpleJdbcInsert), "
            "in a file importing org.springframework.jdbc.",
        ),
    )
}

SQL_RULES["typeorm-sql"] = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-sql",
        "resolved",
        "A scip-typescript index resolves the call to TypeORM's query "
        "method (Repository, EntityManager, DataSource, Connection or "
        "QueryRunner), and the SQL it is passed (string literals, template "
        "strings and + concatenation, the parts the code does not fix "
        "dropped) names this table.",
    )
)

SQL_RULES["sql-text"] = register_rule(
    EvidenceRule(
        "data-contracts.sql-text",
        "pattern_matched",
        "A Python, JavaScript, TypeScript or Go string expression (literals, "
        "templates, + joins, f-strings, %/format templates; the parts the "
        "code does not fix read as bind parameters) held by this "
        "declaration is whole SQL that sqlglot parses strictly and names "
        "this table: it starts with a statement verb written in one case, "
        "and each statement has the clauses prose lacks (a query's FROM, "
        "with more than one bare column in lower case; inserted rows; an "
        "update's SET; a delete's condition unless in capitals; a merge's "
        "source; a truncate only in capitals). Where the text runs (a "
        "driver here, a helper in another file, another service) is not "
        "checked; tables other SQL rules already link from the same "
        "declaration are not linked again.",
    )
)

# A SQL file of the repository whose path code writes: the file's SQL is
# read where the path is written, as SQL text is (sql-text).
SQL_RULES["sql-file"] = register_rule(
    EvidenceRule(
        "data-contracts.sql-file",
        "pattern_matched",
        "A Python, JavaScript, TypeScript or Go string held by this "
        "declaration is the relative path of a .sql file of the repository "
        "(from the file's own folder, as __dirname, Path(__file__).parent "
        "and go:embed read it, or from the repository root), or a Go "
        "//go:embed directive on this variable names one; the file is "
        "whole SQL that names this table, read as sql-text reads a string. "
        "What reads the file is not checked.",
    )
)
SQL_RULES["sql-file-name"] = register_rule(
    EvidenceRule(
        "data-contracts.sql-file-name",
        "name_matched",
        "A Python, JavaScript, TypeScript or Go string held by this "
        "declaration is the relative path of a .sql file that ends exactly "
        "one .sql file path of the repository (read from a package or a "
        "folder the code names elsewhere), and that file is whole SQL "
        "naming this table, read as sql-text reads a string.",
    )
)
# SQL read wherever it is written: its tables are linked only where no
# rule that sees it run links them from the same declaration.
_TEXT_HOWS = ("sql-text", "sql-file", "sql-file-name")

GORM_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-table-name",
        "pattern_matched",
        "The type, in a file importing a Go SQL package, has a TableName() "
        "method that returns this table name as a string literal (GORM's "
        "Tabler interface).",
    )
)
GORM_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-default-table-name",
        "name_matched",
        "The Go struct is a GORM model (it embeds gorm.Model, or is passed "
        "as &T{} or new(T), T of any package, to AutoMigrate or Model in a "
        "file importing gorm.io/gorm) "
        "without a TableName method, and this table is GORM's default name "
        "as GORM's own schema.NamingStrategy{}.TableName computes it, built "
        "at the gorm.io/gorm and jinzhu/inflection versions the model's "
        "module selects (UserModel is user_models). A repository that "
        "configures a NamingStrategy gets no default names; a module whose "
        "GORM cannot be built gets none either, with a gorm_naming_unread "
        "warning.",
    )
)
SQLC_MODEL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sqlc-model",
        "resolved",
        "The Go struct is one sqlc generated: a struct of the models file "
        "(output_models_file_name, models.go by default) in the output folder "
        "of a Go package of the repository's sqlc config (sqlc.yaml, sqlc.yml "
        "or sqlc.json, version 1 packages or version 2 sql entries), and this "
        "is the one table of that package's schema files whose replayed "
        "columns give exactly the struct's fields: by each field's db tag "
        "when every field has one (emit_db_tags), else by sqlc's StructName "
        "of each column (the config's rename map first, then letters and "
        "digits only, compared without case). Neither the struct's nor the "
        "table's name is compared; a struct two tables fit gets no link.",
    )
)
GO_ROW_SCAN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.go-row-scan",
        "resolved",
        "The Go type checker (go/types) resolves a Scan of database/sql, pgx "
        "or sqlx (Row or Rows) called on the result of a query call linked "
        "by go-sql-types (the call itself, or the one variable it is "
        "assigned to), and its argument to this struct's field: Scan copies "
        "the row's columns, in the order the query returns them, into the "
        "values its arguments point to. sqlglot's optimizer gives that order "
        "(SELECT list or RETURNING, aliases and derived tables followed, * "
        "expanded from the table's known columns); a computed value maps no "
        "column, and a Scan whose argument count differs maps nothing.",
    )
)
GO_NAMED_ROW_RULE = register_rule(
    EvidenceRule(
        "data-contracts.go-named-row",
        "resolved",
        "A Go call linked by go-sql-types is sqlx's Get or Select (or their "
        "Context forms), and the Go type checker (go/types) types its "
        "destination argument as a struct of the module, or a pointer or "
        "slice of one: sqlx fills each exported field from the output its "
        "db tag names, else the output named as the field in lower case, "
        'following embedded structs with no tag name and skipping db:"-". '
        "sqlglot's optimizer gives the outputs (the alias, else the column) "
        "and the column each passes on unchanged; a computed value maps no "
        "column.",
    )
)
SCRIPT_ROW_TYPE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.script-row-type",
        "resolved",
        "A JavaScript or TypeScript call linked by script-sql or typeorm-sql "
        "names its row type in its first type argument (node-postgres' "
        "query<Row>, mysql2's query<Row[]>, a tagged sql<Row[]>`...`; "
        "arrays, parentheses and intersections looked through), a SCIP index "
        "resolves that name to an interface, object type alias or class of "
        "the repository, and one of its properties is named as an output of "
        "the statement: the driver gives each row a property per output, "
        "named as the database names it (the alias, else the column). "
        "sqlglot's optimizer gives the outputs and the column each passes on "
        "unchanged; a computed value maps no column.",
    )
)
PYTHON_ROW_CLASS_RULE = register_rule(
    EvidenceRule(
        "data-contracts.psycopg-class-row",
        "resolved",
        "A Python call linked by python-sql runs on a cursor made with, or "
        "given, row_factory=class_row(C) earlier in the same function, a "
        "scip-python index resolves class_row to psycopg.rows.class_row and "
        "C to a class of the repository, and one of C's annotated "
        "class-level names is named as an output of the statement: psycopg "
        "builds each row as C(**row), a keyword argument per output named "
        "as the database names it (the alias, else the column). sqlglot's "
        "optimizer gives the outputs and the column each passes on "
        "unchanged; a computed value maps no column.",
    )
)
GORM_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-column",
        "resolved",
        "A field of a GORM model struct (or of a struct it embeds, gorm.Model "
        "included) that GORM's schema parser stores: the Go type checker "
        "gives the fields, tags, embedding and types (a data type: bool, "
        "number, string, []byte, time.Time, a Valuer or GormDataTyper, or a "
        "type or serializer tag); GORM's own ParseTagSetting and "
        "NamingStrategy.ColumnName, at the GORM version the module selects, "
        "give the column (column tag, else the default name), the embedded "
        "prefix and ignored fields. Declared for a table whose migrations "
        "give no columns.",
    )
)
GORM_COLUMN_ACCESS_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-scip-column-access",
        "resolved",
        "A scip-go index resolves a field selector or a composite literal key "
        "to a column field of a GORM model (data-contracts.gorm-column): an "
        "assignment or literal key writes the column (a literal passed as a "
        "query condition reads it), ++, -- and op= read and write it, any "
        "other selector reads it.",
    )
)
GORM_COLUMN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-column-key",
        "pattern_matched",
        "A column a *gorm.DB call names in a string, in a chain whose model "
        "GORM's call rules give (data-contracts.gorm-call): the SQL "
        "fragments of Where, Or, Not, Having, Select, Pluck, Distinct, "
        "Group and Order (their values folded by the Go type checker) read "
        "the columns sqlglot resolves in them against the model table's "
        "columns (Select in a chain that writes names written columns); "
        "Update and UpdateColumn's column and the string keys of a "
        "map[string]... literal passed to Updates, UpdateColumns or Create "
        "write; those of one passed to Where, Not, Or or a finder read. A "
        "chain with a Table (and Joins) resolves its fragments' aliases "
        "against those tables, through a same-file helper returning one.",
    )
)
GORM_CALL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-call",
        "pattern_matched",
        "A First, Last, Take, Find, FirstOrInit (READS), Create, Save, "
        "Delete (WRITES) or FirstOrCreate "
        "call, or a Model call chained with a reading (Find, Count, Pluck, "
        "Scan, ...) or writing (Update, Updates, Delete, ...) method before any "
        "Association, or an Updates or UpdateColumns call with no Model "
        "in its chain (gorm takes the value as the model), whose "
        "model argument is a GORM model: &T{}, T{}, []T{}, new(T), "
        "make([]T, n) or a parameter or local of the function declared with "
        "such a type. The receiver is not checked to be a *gorm.DB.",
    )
)
GORM_PRELOAD_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-preload",
        "pattern_matched",
        "A reading chain linked by gorm-call that calls Preload also reads "
        "the table of each association it names, as GORM documents: a "
        "field of the model struct (or of the association before it, for "
        "a dotted name) whose type is another GORM model, every step of the "
        "path loaded; clause.Associations loads each of the model's direct "
        "associations. Fields are read from the Go type checker's struct "
        "facts; promoted fields of embedded structs are not followed.",
    )
)
GORM_GENERIC_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-generic-binding",
        "resolved",
        "A GORM call (data-contracts.gorm-call) whose model is a type "
        "parameter of the generic function or generic type it is in names "
        "no table; each place the Go type checker reads instantiating that "
        "declaration with a GORM model (Repo[User], Find[User](db), through "
        "generic declarations passing the parameter on) reads or writes the "
        "model's table.",
    )
)
GORM_PARAMETER_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-parameter-binding",
        "resolved",
        "A GORM call (data-contracts.gorm-call) whose model is a parameter "
        "of the function it is in, declared with an interface type (v any), "
        "names no table; each call of that function the Go type checker "
        "reads giving the parameter a value whose static type is a GORM "
        "model (a save helper called with a *User) reads or writes the "
        "model's table, from the calling function.",
    )
)
GORM_TABLE_TYPES_RULE = register_rule(
    EvidenceRule(
        "data-contracts.gorm-table-name-types",
        "resolved",
        "The Go type checker (go/types) finds a TableName() method of the "
        "type, with no parameters and one return of a constant string, in a "
        "module whose go.mod requires GORM: GORM's Tabler interface names "
        "the type's table.",
    )
)
XORM_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.xorm-table-name",
        "resolved",
        "The Go type checker (go/types) finds a TableName() method of the "
        "type, with no parameters and one return of a constant string, in a "
        "module whose go.mod requires xorm (xorm.io/xorm or go-xorm): xorm's "
        "TableName interface names the type's table.",
    )
)
XORM_CALL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.xorm-call",
        "resolved",
        "The Go type checker resolves a call to a method xorm declares (a "
        "Session, Engine or Interface method): Get, Find, FindAndCount, "
        "Count, Exist, Iterate, Rows and the Sum methods read, Insert, "
        "InsertOne, InsertMulti, Update and Delete write the table of each "
        "of its first three arguments whose static type (through pointers "
        "and slices) is a type xorm-table-name maps.",
    )
)
PRISMA_MODEL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.prisma-model",
        "resolved",
        "Prisma's own schema engine (the prisma-schema-wasm build the "
        "project's Prisma pins) reads a model for this table from the "
        "schema: its @@map name, else the model name.",
    )
)
PRISMA_CLIENT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.prisma-client",
        "pattern_matched",
        "The code calls a reading (findMany, findUnique, count, ...) or "
        "writing (create, update, upsert, delete, ...) Prisma Client method "
        "on a property named like a Prisma model's client name (the model "
        "name, first letter lower case): the one such model of the caller's "
        "namespace, else of the repository. The receiver is not checked to "
        "be a PrismaClient.",
    )
)
# A scalar field of a model's payload type in the Prisma Client prisma
# generate writes (``Prisma/$UserPayload#typeLiteral10:scalars.`...`:
# typeLiteral11:email.``), or of a groupBy row
# (``Prisma/UserGroupByOutputType#typeLiteral10:email.``).
# The prisma-client-js generator declares these in its namespace Prisma
# (``index.d.ts`/Prisma/``); the prisma-client generator (Prisma 7's
# default) in a file per model (``models/`User.ts`/``).
_PRISMA_CLIENT_SCOPE = r"(?:/Prisma/|/models/`\w+\.ts`/)"
_PRISMA_PAYLOAD = re.compile(
    r"^scip-typescript .*" + _PRISMA_CLIENT_SCOPE + r"(?:\$(\w+)Payload#[^ ]*"
    r":scalars\.[^ ]*|(\w+)GroupByOutputType#[^ ]*):(\w+)\.$"
)
PRISMA_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.prisma-column",
        "resolved",
        "Prisma's own schema engine (data-contracts.prisma-model) lists this "
        "scalar field of the model, with its @map name, in the schema's "
        "DMMF; used for a table whose migrations give no columns. The DMMF "
        "leaves out Unsupported and @ignore fields, so the table's columns "
        "are not marked all known.",
    )
)
PRISMA_RELATION_LOAD_RULE = register_rule(
    EvidenceRule(
        "data-contracts.prisma-relation-load",
        "pattern_matched",
        "A reading Prisma Client call (data-contracts.prisma-client) also "
        "reads the table of each relation its select or include returns "
        "rows of (a relation field set to true or to its own query "
        "arguments, at any depth), as Prisma documents; the relation's "
        "model is the one the schema's DMMF names for the field.",
    )
)
PRISMA_COLUMN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.prisma-column-key",
        "pattern_matched",
        "A key of a Prisma Client call's arguments (data-contracts."
        "prisma-client) names a field of the model in Prisma's DMMF: in a "
        "where, cursor, having, select, orderBy, distinct, by or aggregate "
        "it reads the field's column, in a data, create or update it "
        "writes it; a relation key reads (or, written, sets) the foreign "
        "key fields the model holds and its own keys name the related "
        "model's fields. Prisma Client types these objects by the model's "
        "fields, which scip-typescript records as local keys, not "
        "references.",
    )
)
PRISMA_COLUMN_READ_RULE = register_rule(
    EvidenceRule(
        "data-contracts.prisma-scip-column-read",
        "resolved",
        "A scip-typescript index resolves a property access on a row to a "
        "scalar of the model's payload type in the Prisma Client the "
        "project's prisma generate wrote ($<Model>Payload scalars, or a "
        "groupBy row's <Model>GroupByOutputType), and "
        "Prisma's DMMF maps that field to this column of the model's "
        "table: the one such model of the reader's namespace, else of the "
        "repository.",
    )
)
TYPEORM_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-column",
        "resolved",
        "A property of a TypeORM entity (or of a class the entity extends) "
        "is decorated with one of TypeORM's column decorators (@Column, "
        "@PrimaryGeneratedColumn, @CreateDateColumn, ...), or is a "
        "ManyToOne or a OneToOne with @JoinColumn, which holds a foreign "
        "key. Its column is the name its options give, else the name "
        "TypeORM's DefaultNamingStrategy (columnName, or joinColumnName of "
        "the related entity's primary column) at the release the project "
        "pins gives it; declared for a table whose migrations give no "
        "columns. A project that sets a namingStrategy gets only the names "
        "its options give.",
    )
)
TYPEORM_FOREIGN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-foreign-key",
        "resolved",
        "A ManyToOne, or a OneToOne with @JoinColumn, of a TypeORM entity "
        "(or of a class it extends) whose related class is one entity of the "
        "namespace: the entity's table holds a foreign key to the related "
        "entity's table, in the join column data-contracts.typeorm-column "
        "names, to the related entity's primary column (or @JoinColumn's "
        "referencedColumnName).",
    )
)
TYPEORM_COLUMN_ACCESS_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-scip-column-access",
        "resolved",
        "A scip-typescript index resolves a property access to a column "
        "property of a TypeORM entity (data-contracts.typeorm-column): an "
        "assignment to it writes the column; an object key naming it reads "
        "it under a find option (where, order, select...), in an object a "
        "TypeORM find option type is declared for (an annotation, as, "
        "satisfies, or the parameter type of the project function called), "
        "and in the criteria or arguments of a TypeORM repository or entity "
        "manager method that reads; any other object key writes it (values "
        "of save, create, update, or of a project's own method); any other "
        "access reads it.",
    )
)
# scip-typescript symbols of TypeORM's query builder methods and types.
_TYPEORM_BUILDER_METHOD_SYMBOL = re.compile(
    r"scip-typescript npm typeorm \S+ query-builder/.*/\w*QueryBuilder#\w+\(\)\."
)
_TYPEORM_TYPE_SYMBOL = re.compile(r"scip-typescript npm typeorm \S+ .*/(\w+)#")
TYPEORM_COLUMN_KEY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-column-key",
        "pattern_matched",
        "A key of a TypeORM repository call's arguments (find options "
        "where, select and order, the criteria of findBy, delete, update "
        "and the like, the values of save, insert, upsert and update) names "
        "a column property of the entity the index resolves the call to "
        "(data-contracts.typeorm-scip): the call reads it, or writes it in "
        "values. Read by key, as scip-typescript does not resolve the keys "
        "of TypeORM's mapped option types to the entity's properties.",
    )
)
TYPEORM_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-entity-name",
        "pattern_matched",
        "The class is decorated with TypeORM's @Entity (imported from "
        "typeorm) naming this table as a string or as the name option.",
    )
)
TYPEORM_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-default-table-name",
        "name_matched",
        "The class is decorated with TypeORM's @Entity without a name; the "
        "table is the name TypeORM's own DefaultNamingStrategy.tableName "
        "gives the class, run at the typeorm release the project pins "
        "(installed, locked, else the newest release of the declared "
        "range). A custom naming strategy is not read. An entity whose "
        "release cannot be found or installed gets no table, with a "
        "typeorm_naming_unread warning.",
    )
)
TYPEORM_NAMED_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-named-entity",
        "resolved",
        "A call names the class as its one type argument and the entity as "
        "text where TypeORM takes an entity target: the first argument of "
        "TypeORM's getRepository (tree, mongo), a parameter declared with "
        "TypeORM's EntityTarget type (a subclass's getRepository), or a "
        "parameter of the project's own function that passes its value on "
        "to one of those (getRepository<E>(id, 'e')), every call resolved "
        "through a scip-typescript index. The class has no @Entity of its "
        "own; the table is the name TypeORM's naming strategy gives that "
        "text, at the typeorm release the project pins. A class named by two "
        "texts gets none.",
    )
)
TYPEORM_TEXT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-entity-text",
        "resolved",
        "The code fetches a repository by text where TypeORM takes an entity "
        "target (TypeORM's getRepository, a parameter declared EntityTarget, "
        "or a project parameter passing its value on to one, every call "
        "resolved through a scip-typescript index), and the text is the name "
        "(class name) or table of one TypeORM entity, as TypeORM looks it up: "
        "the caller reads (READS) or writes (WRITES) that table, as the "
        "method called on the result says (both when none is).",
    )
)
TABLE_TEXT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.table-name-text",
        "resolved",
        "A table name is given as text where a library takes one (xorm's "
        "and GORM's Table, or an input a framework plugin declares, each "
        "call resolved through a SCIP index), at the call itself or at a call of the project's own "
        "function whose parameter passes its value on to one (followed "
        "through any number of helpers, each call resolved through the "
        "index): the caller reads (READS) or writes (WRITES) that table, as "
        "the library call or the methods chained on it say (both when the "
        "result is held).",
    )
)
TYPEORM_CHILD_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-child-entity",
        "pattern_matched",
        "The class is decorated with TypeORM's @ChildEntity, a single-table "
        "inheritance child, and extends by name a class mapped to this "
        "table: the one such entity of the child's namespace, else of the "
        "repository.",
    )
)
TYPEORM_REPOSITORY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-repository",
        "pattern_matched",
        "In a file importing typeorm or @nestjs/typeorm, the code calls "
        "getRepository or @InjectRepository with a TypeORM entity class "
        "name: the one such entity of the caller's namespace, else of the "
        "repository. A repository called with a TypeORM read method (find, "
        "count and the like) only reads, one called with a write method "
        "(save, update, delete and the like) only writes, and any other "
        "repository reads and writes.",
    )
)
TYPEORM_SCIP_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-scip",
        "resolved",
        "A scip-typescript index resolves the called method to a read "
        "(find, count and the like: READS) or write (save, update, delete "
        "and the like: WRITES) method of TypeORM's Repository, "
        "TreeRepository, MongoRepository or EntityManager, and the entity "
        "class to a TypeORM entity: the receiver's declared type "
        "Repository<E> (a property, parameter or variable, or this in a "
        "class extending it), a TypeORM getRepository(E) call or a variable "
        "holding one, or an entity manager method's first argument; every "
        "name resolved through the index.",
    )
)

TYPEORM_RELATION_LOAD_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-relation-load",
        "resolved",
        "A find of TypeORM's Repository or EntityManager that returns "
        "entities (find, findOne, findBy and the like), linked as for "
        "data-contracts.typeorm-scip, also reads the table of each relation "
        "it loads, as TypeORM documents: the relations its entity marks "
        "eager: true (unless the find sets loadEagerRelations: false), those "
        "its relations option names (object keys or strings, a dotted name "
        "following a relation of a relation), and the eager relations of "
        "every entity so loaded. Each relation's related class is read from "
        "its decorator, as for data-contracts.typeorm-foreign-key.",
    )
)

TYPEORM_GENERIC_RULE = register_rule(
    EvidenceRule(
        "data-contracts.typeorm-generic-binding",
        "resolved",
        "A generic class calls a read (READS) or write (WRITES) method of "
        "TypeORM's Repository on a receiver typed by one of its own type "
        "parameters (Repository<T> in Store<T>), and this class binds that "
        "parameter to a TypeORM entity by extending the generic class, "
        "directly or through generic bases (Users extends Store<User>); the "
        "methods, the parameter and the binding resolved by the TypeScript "
        "checker. The edge is the binding class's: the generic class's "
        "lookups read or write its entity's table through it.",
    )
)

SEQUELIZE_MIGRATION_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sequelize-migration-table",
        "pattern_matched",
        "The code calls createTable (or renameTable, for its new name) with "
        "this literal table on queryInterface or getQueryInterface(), as "
        "Sequelize migrations do. The receiver is not type-checked.",
    )
)
SEQUELIZE_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sequelize-table-name",
        "pattern_matched",
        "A Sequelize model (a class extending Model from sequelize or "
        "sequelize-typescript, initialized with init or decorated with "
        "@Table, or a define call) names this table with a literal "
        "tableName option.",
    )
)
SEQUELIZE_INCLUDE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sequelize-include",
        "pattern_matched",
        "A reading static call linked by sequelize-call (findAll, findOne, "
        "...) whose options' include names a model (written as the model, "
        "{ model }, or an array of them, nested includes too) also reads "
        "that model's table, as Sequelize documents; the model name is "
        "resolved as the call's own receiver is. Includes by association "
        "name are not read.",
    )
)
SEQUELIZE_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sequelize-default-table-name",
        "name_matched",
        "A Sequelize model without tableName: Sequelize 6's default name, the "
        "model name pluralized by the inflection package 1.13 (underscored "
        "with underscored, kept with freezeTableName), the options of the "
        "model over the define options given to new Sequelize. beforeDefine "
        "hooks are not read.",
    )
)
SEQUELIZE_CALL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.sequelize-call",
        "pattern_matched",
        "The code calls a static query (findAll, findOne, count, ...) or "
        "persistence (create, update, destroy, bulkCreate, ...) method on a "
        "Sequelize model named by an imported or local binding (User, "
        "db.User, sequelize.models.User): the one model of that name in the "
        "caller's namespace, else in the repository. Instance methods and "
        "associations are not read.",
    )
)

DOCTRINE_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.doctrine-table",
        "pattern_matched",
        "A Doctrine entity (#[ORM\\Entity], an @ORM\\Entity docblock "
        "annotation or an <entity> of a .orm.xml mapping) names this table "
        "with a literal Table name; a single-table subclass takes its root "
        "entity's table. Also a literal JoinTable name.",
    )
)
DOCTRINE_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.doctrine-default-table",
        "name_matched",
        "A Doctrine entity without a Table name: its short class name under "
        "the configured naming strategy (DefaultNamingStrategy keeps it, "
        "UnderscoreNamingStrategy snake-cases it, number aware from ORM 3 or "
        "with underscore_number_aware). Left out when the strategy is custom "
        "or a metadata listener renames tables.",
    )
)
DOCTRINE_CALL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.doctrine-call",
        "pattern_matched",
        "The code reads an entity's table through its repository (the "
        "repository's own createQueryBuilder and finders, finders on a "
        "property or parameter typed with the repository class, "
        "getRepository(X::class) finders, EntityManager find(X::class)) or a "
        "query builder from(X::class), or writes it with update/delete"
        "(X::class) or persist/remove of a variable typed with the entity "
        "class (a parameter, property or new X()). Receivers other than "
        "these types are not type-checked.",
    )
)
DOCTRINE_DQL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.doctrine-dql",
        "pattern_matched",
        "DQL text the code fixes, passed to createQuery or setDQL, names this "
        "entity (fully qualified, through X::class, or as a Bundle:Entity "
        "alias of a bundle class of the repository) in a FROM or JOIN "
        "(READS) or as the target of UPDATE or DELETE (WRITES); association "
        "joins are not followed. The receiver is not type-checked.",
    )
)
MONGOOSE_COLLECTION_RULE = register_rule(
    EvidenceRule(
        "data-contracts.mongoose-collection",
        "pattern_matched",
        "A Mongoose model (model(name, schema) on mongoose, a connection or "
        "the model import of mongoose) names this collection with a literal "
        "collection argument or its schema's literal collection option. A "
        "discriminator maps to its base model's collection.",
    )
)
MONGOOSE_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.mongoose-default-collection",
        "name_matched",
        "A Mongoose model without a collection: the model name pluralized "
        "by mongoose's default pluralize, the same under every mongoose "
        "major the package manifests allow (5, 6 and 7 or later differ). "
        "Left out when the code sets its own pluralize function.",
    )
)
MONGOOSE_CALL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.mongoose-call",
        "pattern_matched",
        "The code calls a static query (find, findOne, countDocuments, "
        "aggregate, ...) or write (create, updateOne, deleteMany, ...) "
        "method on a Mongoose model: a binding of the model in the file, an "
        "import that resolves to a file exporting it, mongoose.model(name) "
        "or mongoose.models.name. Instance methods (doc.save()) and query "
        "chains held in variables are not read.",
    )
)

DOCUMENT_COLLECTION_RULE = register_rule(
    EvidenceRule(
        "data-contracts.document-collection",
        "resolved",
        "A type system resolves the call to a document database driver's "
        "read or write (Go: go/types; Python: the scip-python index): "
        "MongoDB's Collection find, find_one, aggregate, insert_one, "
        "update_many, delete_one, ... (Go, pymongo, motor); Firestore's "
        "DocumentRef get, set, update, delete, CollectionRef stream, add, "
        "Query documents, and a transaction's or batch's get, set, create, "
        "update, delete. The expression it reads or writes starts, in its "
        "receiver or arguments, from a collection opened by its constant "
        "name (MongoDB Database.Collection, get_collection; Firestore "
        "Client.Collection, DocumentRef.Collection, CollectionGroup; a path "
        "counts by its last collection segment): directly, through a name "
        "whose declaration (the SCIP index; else an assignment before it "
        "in the function) assigns it from one, through a call of a "
        "repository function whose body opens exactly one collection, or, "
        "for pymongo, as the attribute or item a collection receiver is "
        "accessed by on its database (db.users, db['users']) when the "
        "repository declares no such name.",
    )
)

MONGODB_COLLECTION_RULE = register_rule(
    EvidenceRule(
        "data-contracts.mongodb-collection",
        "pattern_matched",
        "In a file importing mongodb, mongoose or mongoskin (as a value or in "
        "a typeof import() type), or below a package.json that depends on "
        "one, the code opens "
        "a MongoDB driver collection by its literal name, "
        "<db>.collection('name'), on a database handle: x.db, x.db(...), "
        "x.connection, a || or ?? of handles, or a name the file binds (by "
        "declarations and assignments) only to handles or "
        "types as mongodb's Db. A read method (find, aggregate, ...) on the "
        "collection, directly or through a variable holding it in the same "
        "function, or through this.f anywhere in the file when the "
        "collection is assigned to this.f, "
        "gives READS, a write method (insertOne, updateMany, ensureIndex, "
        "drop, ...) gives WRITES, and any other use gives both. The name is "
        "the collection itself; no pluralizing applies.",
    )
)

KNEX_QUERY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.knex-query",
        "pattern_matched",
        "In a file importing knex or below a package.json depending on it, "
        "a Knex query names this table by a literal: K('t'), K.table('t'), "
        "K.batchInsert('t', ...), or table/from/into/join (and the other "
        "*join methods) in a builder chain rooted at a Knex instance, outside "
        "K.schema. An instance is a name knex or a .knex property, a name "
        "bound to a call of the imported knex factory, a parameter typed "
        "Knex or Knex.Transaction, or the parameter of a callback passed to "
        "an instance's transaction(). Alias (t as x) and schema are dropped. "
        "insert, update, del/delete, truncate, increment, decrement, upsert "
        "or merge on the chain, or on a variable holding the query in the "
        "same function, gives WRITES; otherwise READS. Joined tables are "
        "READS.",
    )
)
OBJECTION_MODEL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.objection-model-table",
        "pattern_matched",
        "A class extending objection's Model, directly or through classes of "
        "the project, with a static tableName written as a string (a static "
        "property or a getter returning it) maps to that table, as objection "
        "documents. Bases are followed through the file and the project "
        "modules its imports resolve to.",
    )
)
OBJECTION_QUERY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.objection-query",
        "pattern_matched",
        "X.query() on a name standing for an objection model (declared in the "
        "file or imported from the project module declaring it), or "
        "this.query() in a static method of one, starts a Knex query builder "
        "on the model's table, read as data-contracts.knex-query reads one. "
        "objection's own writing methods (patch, insertAndFetch, "
        "patchAndFetchById, updateAndFetchById, deleteById, insertGraph, "
        "upsertGraph, relate, unrelate) write it; findById and the *ById "
        "methods pick rows by the model's idColumn (id unless the class sets "
        "one as a string). relatedQuery('r') and $relatedQuery('r') run on the "
        "relation's table (its modelClass model's, else join.to's) and a "
        "many-to-many relation's join table; $query() on an instance runs on "
        "its model's table (this in a model method, a name typed as the "
        "model or assigned only from its queries; for $relatedQuery else the "
        "one model declaring the relation). Eager loads (withGraphFetched, "
        "withGraphJoined, eager, joinEager, fetchGraph) with a literal "
        "relation expression read each named relation's tables.",
    )
)
MIKRO_ORM_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.mikro-orm-table",
        "pattern_matched",
        "A class decorated @Entity from a @mikro-orm package, not abstract, "
        "whose options set tableName (or collection) to this name.",
    )
)
MIKRO_ORM_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.mikro-orm-default-table-name",
        "pattern_matched",
        "A MikroORM entity as data-contracts.mikro-orm-table without "
        "tableName: classToTableName of MikroORM's default naming strategy, "
        "the class name in snake_case (UnderscoreNamingStrategy), or in "
        "kebab-case below a package depending on @mikro-orm/mongodb "
        "(MongoNamingStrategy). A configured namingStrategy is not read.",
    )
)
MIKRO_ORM_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.mikro-orm-column",
        "pattern_matched",
        "A property of a MikroORM entity (or of a class it extends) "
        "decorated Property, PrimaryKey, SerializedPrimaryKey or Enum, or "
        "ManyToOne or an owning OneToOne: fieldName, else the default naming "
        "strategy's propertyToColumnName (snake_case; as written for "
        "MongoDB), with _id for a join column in SQL. Declared where "
        "migrations give the table no columns.",
    )
)
MIKRO_ORM_CALL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.mikro-orm-call",
        "pattern_matched",
        "In a file importing a @mikro-orm package or below a package.json "
        "depending on one, an EntityManager or EntityRepository method that "
        "reads (find, findOne, findAll, findAndCount, count, ...) or writes "
        "(create, insert, nativeUpdate, nativeDelete, upsert, ...) on a "
        "MikroORM entity named by its unique class name: the first argument "
        "of an EntityManager call, or the entity of the repository the "
        "receiver holds (typed EntityRepository<X> or a repository class "
        "extending it, @InjectRepository(X), or assigned "
        "em.getRepository(X)). persist, persistAndFlush, remove and "
        "removeAndFlush write the entity of the instance they take (a name "
        "its function assigns from new X(), create or findOne, or types as "
        "X). Keys of the where object read the properties' columns, keys of "
        "the data object write them.",
    )
)
BUN_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.bun-table",
        "resolved",
        "A struct the Go type checker reads embedding bun.BaseModel "
        "(github.com/uptrace/bun) whose bun tag names the table (its table "
        "option, else its name), as bun's schema reads it; the schema prefix "
        "is dropped. A model without one (bun's inflected default) is not "
        "read.",
    )
)
BUN_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.bun-column",
        "resolved",
        "An exported field of such a model: its bun tag's column option, else "
        "its tag name, else bun's internal.Underscore of the Go name; fields "
        "tagged - or with rel or m2m are not columns. Declared where "
        "migrations give the table no columns.",
    )
)
BUN_QUERY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.bun-query",
        "resolved",
        "The Go type checker types a call's receiver as one of bun's query "
        "builders: Model(x) with x (through pointers and slices) a bun model "
        'type, or Table("t") with a name the code fixes, reads the table on '
        "a SelectQuery and writes it on an InsertQuery, UpdateQuery, "
        "DeleteQuery or MergeQuery.",
    )
)
BEEGO_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.beego-table",
        "resolved",
        "The Go type checker types a value passed to a beego ORM method "
        "(QueryTable, Read, Insert, Update, Delete and the like, of "
        "github.com/beego/beego/v2/client/orm or astaxie/beego/orm) as this "
        "struct: its table is its TableName() constant, else beego's "
        "snakeString of the type name, with the prefix or suffix a "
        "RegisterModelWithPrefix or RegisterModelWithSuffix call gives it.",
    )
)
BEEGO_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.beego-column",
        "resolved",
        "An exported field of such a model, named as beego's getColumnName "
        "does: its orm tag's column(...), else snakeString of the field name "
        '(with _id for rel(fk) and rel(one)); orm:"-", reverse and m2m '
        "fields are not columns. A repository that sets a name strategy "
        "keeps only tagged names.",
    )
)
BEEGO_QUERY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.beego-query",
        "resolved",
        "The Go type checker resolves a call to a beego ORM method given such "
        "a model, or QueryTable given a table name the code fixes: Read, "
        "QueryTable and LoadRelated read the table, Insert, Update and Delete "
        "write it (a QuerySeter's Update or Delete writes the table of the "
        "QueryTable its chain starts at). Column names in Filter, Exclude, "
        "OrderBy and Values expressions are read, and those Read and Update "
        "are given are read or written.",
    )
)
ENT_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.ent-table",
        "pattern_matched",
        "A Go file ent generated (its first line: Code generated by ent, DO "
        "NOT EDIT) declares a Table string constant: the schema type's table, "
        "declared by the type's generated package.",
    )
)
ENT_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.ent-column",
        "pattern_matched",
        "A Field* string constant of that generated file: a column of the "
        "type's table, under the Go name ent gives the field (FieldCreatedAt "
        "is CreatedAt). Declared where migrations give the table no columns.",
    )
)
ENT_CALL_RULE = register_rule(
    EvidenceRule(
        "data-contracts.ent-builder-call",
        "resolved",
        "The Go type checker types a call's receiver as a builder ent "
        "generated for a schema type, in the package above the type's own "
        "(UserClient, UserQuery, UserSelect, UserGroupBy read; UserCreate, "
        "UserCreateBulk, UserUpdate, UserUpdateOne, UserDelete, UserDeleteOne "
        "write). A method that runs the statement (Only, All, First, Count, "
        "Exist, IDs, Scan, Get, Save, Exec and their X forms) reads or "
        "writes the type's table; Set*, Add* and Clear* on a writing builder "
        "write the field's column. Calls in generated files are not read.",
    )
)
ENT_PREDICATE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.ent-predicate",
        "pattern_matched",
        "A call of a field predicate ent generates in a type's package "
        "(user.NameEQ, user.AgeGT, ...: a field's Go name followed by EQ, "
        "NEQ, In, NotIn, GT, GTE, LT, LTE, Contains, HasPrefix, HasSuffix, "
        "EqualFold, ContainsFold, IsNil or NotNil), from a file importing "
        "that package by its import path: the code reads the field's column.",
    )
)
PEEWEE_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.peewee-table",
        "pattern_matched",
        "A class extending peewee's Model (or a playhouse model class such "
        "as FTS5Model), imported from peewee or playhouse by name, with *, "
        "or through the module, directly or through classes of the project "
        "named by a unique class name, whose Meta sets table_name (db_table "
        "in peewee 2) to this name.",
    )
)
PEEWEE_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.peewee-default-table-name",
        "pattern_matched",
        "A peewee model as data-contracts.peewee-table without "
        "Meta.table_name: peewee's own default, the class name in lower case "
        "with non-word characters made _ (its snake case when "
        "legacy_table_names is False in its Meta or a base's). Models whose "
        "Meta (or a base's) sets table_function, and classes other models "
        "extend that declare no fields of their own, get none.",
    )
)
PEEWEE_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.peewee-column",
        "pattern_matched",
        "A field of a peewee model (or of a class it extends) assigned a "
        "peewee or playhouse field class: its column is column_name, else "
        "the field name, with _id after it for a ForeignKeyField not "
        "already ending in _id; an implicit id when no field is the primary "
        "key and Meta sets none. ManyToManyField holds no column. Declared "
        "for a table whose migrations give no columns.",
    )
)
PEEWEE_QUERY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.peewee-query",
        "pattern_matched",
        "A query method called on a class written by the unique name of a "
        "peewee model: select, get, get_or_none, get_by_id, filter, exists "
        "and count read, create, insert*, replace*, update, delete* and "
        "bulk_* write, get_or_create does both; save() or delete_instance() "
        "on an instance writes (self, or a name assigned only from the "
        "model). A model given to join, join_from, switch or select of a "
        "chain starting at a model is read. Model.field read anywhere reads "
        "that column, a Model.field key of a dict given to update, insert or "
        "replace writes it, and keyword arguments of get, filter and the "
        "like read the fields they name, those of create and update write "
        "them.",
    )
)
TORTOISE_TABLE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.tortoise-table",
        "pattern_matched",
        "A class extending Tortoise ORM's Model (imported from tortoise or "
        "tortoise.models, directly or through classes of the project named "
        "by a unique class name), not abstract, whose Meta sets table to "
        "this name.",
    )
)
TORTOISE_DEFAULT_RULE = register_rule(
    EvidenceRule(
        "data-contracts.tortoise-default-table-name",
        "pattern_matched",
        "A Tortoise model as data-contracts.tortoise-table without "
        "Meta.table: Tortoise's own default, the class name in lower case "
        "(an app's table_name_generator is not read).",
    )
)
TORTOISE_COLUMN_RULE = register_rule(
    EvidenceRule(
        "data-contracts.tortoise-column",
        "pattern_matched",
        "A field of a Tortoise model (or of a class it extends) assigned a "
        "tortoise field class: its column is source_field, else the field "
        "name, with _id after it for a ForeignKeyField or OneToOneField; an "
        "implicit id when no field is the primary key. Many-to-many and "
        "backward relations hold no column. Declared for a table whose "
        "migrations give no columns.",
    )
)
TORTOISE_QUERY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.tortoise-query",
        "pattern_matched",
        "A queryset method called on a class written by the unique name of "
        "a Tortoise model (User.filter, models.User.create): filter, get, "
        "all, first, count and the like read, create, update, delete and "
        "bulk_* write, get_or_create and update_or_create do both. save() or "
        "delete() on an instance writes its model's table: self in a model "
        "method, or a name its function assigns only from the model's "
        "constructor or queries or types as the model. Keyword arguments of "
        "filter, exclude, get and the like read the fields they name (the "
        "part before __), those of create and update write them.",
    )
)
KNEX_CREATE_RULE = register_rule(
    EvidenceRule(
        "data-contracts.knex-create-table",
        "pattern_matched",
        "K.schema.createTable('t', ...) or createTableIfNotExists (also after "
        "withSchema) on a Knex instance, as data-contracts.knex-query defines "
        "one, declares this table.",
    )
)

MONGOOSE_REPOSITORY_RULE = register_rule(
    EvidenceRule(
        "data-contracts.mongoose-repository-call",
        "pattern_matched",
        "A Mongoose model held in a field of a repository class: the class's "
        "constructor passes the model to super(), and a base class sets the "
        "field from that constructor parameter. The code calls a query or "
        "write method on this.field in the subclass, or calls a method the "
        "class inherits, on this or on a property whose declared type is "
        "the class, and that inherited method's body (with the methods it "
        "calls on this) makes those calls on the field.",
    )
)


def _nearest(candidates, scope):
    """The tables of (scope, table) candidates in the user's own namespace
    when it has any, else all of them."""
    own = {t for s, t in candidates if s == scope}
    return own or {t for _, t in candidates}


def _evidence(rule):
    return {"evidence_type": rule.evidence_type, "rule_id": rule.rule_id}


def _is_test_source(path):
    return path.startswith("src/test/") or "/src/test/" in path


def _is_ruby_test(path):
    """Rails, Laravel and Symfony test trees (test/, tests/, Tests/, spec/
    and their nested copies) and vendored third-party code (vendor/, where
    Bundler caches gems and Composer installs packages)."""
    return any(
        part in ("test", "tests", "Tests", "spec", "vendor")
        for part in path.split("/")[:-1]
    )


def _is_script_test(path):
    """JavaScript and TypeScript test sources: test trees (test/, tests/,
    __tests__/, spec/) and ``*.test.*`` / ``*.spec.*`` files."""
    parts = path.split("/")
    return any(p in ("test", "tests", "__tests__", "spec") for p in parts[:-1]) or bool(
        re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", parts[-1])
    )


def _gorm_tag(tag, key):
    """The value of ``key`` in a raw Go struct tag's ``gorm:"..."``
    settings (keys are case-insensitive, as GORM reads them), or None."""
    found = re.search(r'(?:^|\s)gorm:"([^"]*)"', tag or "")
    for setting in (found.group(1) if found else "").split(";"):
        name, _, value = setting.partition(":")
        if name.strip().lower() == key.lower() and value.strip():
            return value.strip()
    return None


def gorm_foreign_keys(models, structs, targets, attrs, link):
    """Link each relation of a GORM model struct to another model as the
    foreign key of the table holding the key column
    (``GORM_FOREIGN_KEY_RULE``): ``models`` maps a model key to its struct,
    ``structs`` a type to its struct, ``targets`` and ``attrs`` a model key
    to its table and its {Go field name: DbColumn}."""

    def key_of(type_):
        struct = structs.get(type_)
        if struct is None:
            return None
        key = (struct.file.rpartition("/")[0], type_[1])
        return key if key in targets else None

    def column(key, field):
        """The DbColumn of a model's field, named as a gorm tag names one:
        its Go field name or its column name, in any case."""
        fields = attrs.get(key) or {}
        # GORM looks a name up as a column name first, then as a field.
        for c in sorted(fields.values()):
            if c.rpartition("::column::")[2] == field:
                return c
        if field in fields:
            return fields[field]
        wanted = field.lower()
        return next(
            (
                c
                for name, c in sorted(fields.items())
                if wanted in (name.lower(), c.rpartition("::column::")[2].lower())
            ),
            None,
        )

    seen = set()
    for owner_key, struct in sorted(models.items()):
        for f in struct.fields:
            if f.embedded or f.kind not in ("struct", "many") or f.type is None:
                continue
            related_key = key_of(tuple(f.type))
            if related_key is None or related_key == owner_key:
                continue
            named = _gorm_tag(f.tag, "foreignKey")
            references = _gorm_tag(f.tag, "references") or "ID"
            # Has one / has many: the related struct holds the key.
            held = column(related_key, named or struct.type[1] + "ID")
            if held is not None:
                child, parent, key_column = related_key, owner_key, held
                referenced = column(owner_key, references)
            elif f.kind == "struct":
                # Belongs to: this struct holds the key.
                key_column = column(owner_key, named or f.name + "ID")
                if key_column is None:
                    continue
                child, parent = owner_key, related_key
                referenced = column(related_key, references)
            else:
                continue
            # Both sides of one relation (has many, belongs to) name it.
            if (child, parent, key_column) in seen:
                continue
            seen.add((child, parent, key_column))
            link(
                "REFERENCES_TABLE",
                (["DbTable", "Contract"], targets[child]),
                targets[parent],
                GORM_FOREIGN_KEY_RULE,
                {
                    "file_path": struct.file,
                    "line": f.line,
                    "columns": [key_column.rpartition("::column::")[2]],
                    "referenced_columns": [referenced.rpartition("::column::")[2]]
                    if referenced
                    else [],
                },
            )


def table_name(repo_url, scope, name):
    return f"{repo_url}::{scope or '.'}::db-table::{name}"


def _merge_nested_tables(tables, columns, relationships, manifests, repo_url):
    """Make a table a nested package uses one node with the same-named table
    of an enclosing package (or the repository's top level), the way a name
    resolves to its nearest enclosing definition. A table is declared by a
    DECLARES edge (CREATE TABLE, a migration, a schema model or table
    definition). A table the package declares itself stays its own. One it
    uses without declaring resolves to the nearest enclosing package that
    declares it. When none does (the tables are created in another
    repository, or by code the rules do not read), the users share the
    outermost enclosing user's table, marked
    ``creator_unresolved``, rather than being split without evidence of
    different databases. Sibling packages stay apart, as do tables in a
    Spring datasource or Compose database namespace. Rewrites ``tables``,
    ``columns`` and ``relationships`` in place; returns (tables resolved to
    a declaration, tables merged with no declaration found)."""

    def directory(scope):
        return "" if scope == "" else posixpath.dirname(scope)

    def encloses(outer, scope):
        inside, around = directory(scope), directory(outer)
        return around != inside and (around == "" or inside.startswith(around + "/"))

    declared = {
        r.target_match.get("qualified_name")
        for r in relationships
        if r.type == "DECLARES"
    }
    by_name = defaultdict(set)
    for scope, name in tables:
        if scope == "" or scope in manifests:
            by_name[name].add(scope)
    renamed, unresolved = {}, set()
    for name, scopes in by_name.items():
        if len(scopes) < 2:
            continue
        declaring = {s for s in scopes if table_name(repo_url, s, name) in declared}
        for scope in scopes - declaring:
            found = [o for o in declaring if encloses(o, scope)]
            if found:
                target = max(found, key=lambda o: len(directory(o)))
                renamed[(scope, name)] = (target, name)
                continue
            users = [o for o in scopes - declaring if encloses(o, scope)]
            if users:
                target = min(users, key=lambda o: len(directory(o)))
                renamed[(scope, name)] = (target, name)
                unresolved.add((target, name))
    if not renamed:
        return 0, 0
    names = {
        table_name(repo_url, *old): table_name(repo_url, *new)
        for old, new in renamed.items()
    }
    scopes = {table_name(repo_url, *new): new[0] for new in renamed.values()}

    def rename(qualified):
        if qualified in names:
            return names[qualified]
        head, marker, tail = qualified.partition("::column::")
        if marker and head in names:
            return names[head] + marker + tail
        return qualified

    for old, new in renamed.items():
        node = tables.pop(old)
        kept = tables.get(new)
        if kept is None:
            node.properties.update(
                qualified_name=table_name(repo_url, *new), scope=new[0]
            )
            tables[new] = node
        elif node.properties.get("columns_read"):
            kept.properties["columns_read"] = True
    for qualified in list(columns):
        new = rename(qualified)
        if new == qualified:
            continue
        node = columns.pop(qualified)
        if new not in columns:
            node.properties.update(
                qualified_name=new, scope=scopes[new.partition("::column::")[0]]
            )
            columns[new] = node
    seen, kept = set(), []
    for relationship in relationships:
        for match in (relationship.source_match, relationship.target_match):
            if "qualified_name" in match:
                match["qualified_name"] = rename(match["qualified_name"])
        key = (
            relationship.type,
            json.dumps(relationship.source_match, sort_keys=True, default=str),
            json.dumps(relationship.target_match, sort_keys=True, default=str),
            json.dumps(relationship.properties, sort_keys=True, default=str),
        )
        if key not in seen:
            seen.add(key)
            kept.append(relationship)
    relationships[:] = kept
    for key in unresolved:
        tables[key].properties["creator_unresolved"] = True
    without = sum(1 for new in renamed.values() if new in unresolved)
    return len(renamed) - without, without


def _possibly_shared_tables(tables, relationships, manifests, repo_url):
    """For each table name that a package or the repository's top level
    uses without declaring it, while another table node of that name
    exists, a table node named ``<repo>::?::db-table::<name>`` linked with
    POSSIBLY_SHARED both ways to each such package's table and to the one
    table of that name the repository declares, when exactly one does (two
    or more declared tables are kept apart: each creator owns its own). A
    table of a database a deployment or datasource names joins only when
    the repository declares exactly one table of that name and that table
    belongs to no named database. The
    users may share one database's table (created in another repository,
    by operators, or by the one creator), and an impact walk crosses it
    with name_matched evidence. Returns (nodes, relationships)."""
    declared = {
        r.target_match.get("qualified_name")
        for r in relationships
        if r.type == "DECLARES"
    }
    users, creators, named = defaultdict(list), defaultdict(list), defaultdict(list)
    placed = {}
    for (scope, name), node in tables.items():
        qualified = node.properties["qualified_name"]
        if qualified in declared:
            creators[name].append(qualified)
            placed[name] = scope.startswith(("compose:", "datasource:"))
        elif scope == "" or scope in manifests:
            users[name].append(qualified)
        elif scope.startswith(("compose:", "datasource:")):
            # A database a deployment or datasource names: its table may be
            # created by the one schema the repository keeps elsewhere, but
            # it is not joined to other users of the name (their databases
            # differ).
            named[name].append(qualified)
    nodes, links = [], []
    for name in sorted(set(users) | set(named)):
        creator = creators[name] if len(creators[name]) == 1 else []
        # Another named database's table never joins one that is itself a
        # named database's table: those are different databases.
        unplaced = creator and not placed[name]
        linked = (
            sorted(users[name]) + (sorted(named[name]) if unplaced else []) + creator
        )
        if len(linked) < 2:
            continue
        shared = f"{repo_url}::?::db-table::{name}"
        nodes.append(
            NodeData(
                ["DbTable", "Contract"],
                {
                    "qualified_name": shared,
                    "repo_url": repo_url,
                    "name": name,
                    "display_name": f"{name} (possibly shared)",
                    "protocol": "sql",
                    "scope": "?",
                    "creator_unresolved": not creators[name],
                    "possibly_shared": True,
                },
            )
        )
        for table in linked:
            for source, target in ((table, shared), (shared, table)):
                links.append(
                    RelationshipData(
                        "POSSIBLY_SHARED",
                        ["DbTable", "Contract"],
                        {"qualified_name": source, "repo_url": repo_url},
                        ["DbTable", "Contract"],
                        {"qualified_name": target, "repo_url": repo_url},
                        _evidence(POSSIBLY_SHARED_RULE),
                    )
                )
    return nodes, links


def _sql_files(root, include, exclude, suffix=".sql"):
    from fnmatch import fnmatch

    found = []
    for directory, dirs, names in os.walk(root):
        dirs[:] = kept_directories(directory, dirs)
        for name in sorted(names):
            if not name.lower().endswith(suffix):
                continue
            path = os.path.relpath(os.path.join(directory, name), root).replace(
                os.sep, "/"
            )
            if (
                any(fnmatch(path, p) for p in include)
                and not any(fnmatch(path, p) for p in exclude)
                and not _is_test_source(path)
            ):
                found.append(path)
    return found


# Engine diagnostics that stop the walk over source files.
SOURCE_LIMITS = {"file_count_limit", "total_byte_limit"}


@register_tool
class DataContractTool(AnalysisTool):
    def __init__(self, repo_path, max_files=DEFAULT_MAX_FILES):
        super().__init__(repo_path)
        self.last_facts = None
        self.max_files = max_files

    def _get_metadata(self):
        return ToolMetadata(
            name="data-contracts",
            version=__version__,
            capabilities={ToolCapability.DEPENDENCY_ANALYSIS},
            supported_languages=set(SUPPORTED_LANGUAGES),
            requires_binary=False,
            binary_name=None,
            performance_class="unmeasured",
        )

    async def check_availability(self):
        return importlib.util.find_spec("tree_sitter") is not None and any(
            importlib.util.find_spec(f"tree_sitter_{language}") is not None
            for language in SUPPORTED_LANGUAGES
        )

    async def analyze(
        self,
        repo_url,
        languages=None,
        file_patterns=None,
        skip_patterns=None,
        scip_indexes=(),
    ):
        """``scip_indexes`` are pairs of an ingested SCIP index (with the
        workspace's file paths) and its receipt digest, as the tree-sitter
        tool takes them: SQLAlchemy model names in the files they cover link
        to the class the index resolves them to."""
        try:
            return await self._analyze(
                repo_url, languages, file_patterns, skip_patterns, scip_indexes
            )
        finally:
            # The per-file facts read serve the next run (a save).
            keep_file_facts()
            forget_definitions()

    async def _analyze(
        self, repo_url, languages, file_patterns, skip_patterns, scip_indexes
    ):
        started = time.monotonic()
        selected = tuple(
            sorted(
                set(SUPPORTED_LANGUAGES)
                & set(SUPPORTED_LANGUAGES if languages is None else languages)
            )
        )
        if not selected:
            raise ValueError(
                "data-contracts reads "
                + ", ".join(SUPPORTED_LANGUAGES)
                + " (and SQL files) only"
            )
        include = ("*",) if file_patterns is None else tuple(file_patterns)
        exclude = () if skip_patterns is None else tuple(skip_patterns)
        result = analyze_repository(
            self.repo_path,
            repository_id=repo_url,
            languages=selected,
            include=include,
            exclude=exclude,
            max_files=self.max_files,
        )
        root = Path(self.repo_path).resolve()
        # JavaScript and TypeScript imports resolve through the compiler.
        result = ts_modules.with_compiler_modules(result, root)
        # A syntax error in source the language's own parser accepts is the
        # grammar's gap, not broken source.
        result, gaps = grammar_gaps.settled(result, root)
        scan = scan_components(root, include=include, exclude=exclude)
        packages = {c: c for c in scan.components if c.kind in PACKAGE_KINDS}
        cache = {}

        config = SpringConfig(root)
        datasources = {}

        # Compose build contexts, and the databases each one's services name
        # in connection URLs.
        contexts, compose_keys = set(), {}
        contexts.update(
            c.context
            for c in scan.components
            if c.kind == "compose_service" and c.context is not None
        )
        selected = {c.manifest for c in scan.components if c.kind == "compose_service"}
        projects = deploy_facts.collect(root, skipped=SKIPPED_DIRECTORIES).compose
        for context, key in compose_databases(
            p for p in projects if p.file in selected
        ):
            compose_keys.setdefault(context, set()).add(key)
        init_scripts = compose_init_scripts([p for p in projects if p.file in selected])

        def compose_database(path):
            """The one database that the services of the deepest Compose build
            context enclosing the file name in connection URLs, or None."""
            enclosing = [c for c in contexts if c == "" or path.startswith(c + "/")]
            if not enclosing:
                return None
            keys = compose_keys.get(max(enclosing, key=len), set())
            return next(iter(keys)) if len(keys) == 1 else None

        def scope(path):
            """The table namespace of a file: its module's datasource URL when
            the Spring configuration fixes one persistent database, else the
            one Compose database its build context's services connect to, else
            its nearest package."""
            module = _module_root(root, path)
            if module is not None:
                if module not in datasources:
                    urls = config.values(path, "spring.datasource.url") or []
                    url = urls[0] if len(urls) == 1 else None
                    datasources[module] = (
                        url
                        if url
                        and "${" not in url
                        and not any(m in url.lower() for m in IN_MEMORY)
                        else None
                    )
                if datasources[module]:
                    return "datasource:" + datasources[module]
            database = compose_database(path)
            if database is not None:
                return database
            # A script a database service mounts into its initialization
            # directory creates its tables in that database.
            for source, key in init_scripts:
                if source == "" or path == source or path.startswith(source + "/"):
                    return key
            nearest = _nearest_packages(path, packages, cache)
            return min((c.manifest for c in nearest), default="")

        ddl, unreadable, digests, prisma, mapper_statements = [], [], {}, [], []
        sql_queries = []
        for path in _sql_files(root, include, exclude, ".xml"):
            content = (root / path).read_bytes()
            if b"<mapper" not in content:
                continue
            found = extract_mybatis_xml(path, content)
            if found is not None:
                digests[path] = sha256(content).hexdigest()
                mapper_statements.extend(found)
        doctrine_mapped = []  # entities of .orm.xml mapping files
        for path in _sql_files(root, include, exclude, ".orm.xml"):
            content = (root / path).read_bytes()
            found = doctrine_xml(path, content)
            if found:
                digests[path] = sha256(content).hexdigest()
                doctrine_mapped.extend(found)
        prisma_texts = {}
        foreign_keys, foreign_keys_unparsed = [], []
        # Keys of the tables code builds (Alembic, schema statements Go code
        # runs, CREATE TABLE in SQL text the code runs).
        code_keys = []
        for path in _sql_files(root, include, exclude, ".prisma"):
            content = (root / path).read_bytes()
            digests[path] = sha256(content).hexdigest()
            try:
                prisma_texts[path] = content.decode("utf-8")
            except UnicodeDecodeError:
                unreadable.append(path)
        # Prisma's own schema engine, the build the project's Prisma pins.
        prisma_read = read_schemas(root, prisma_texts) if prisma_texts else SchemaRead()
        prisma.extend(prisma_read.models)
        drizzle_folders, drizzle_keys, drizzle_unread = {}, [], []
        foreign_keys_superseded = {"prisma": 0}

        def prisma_migrations(path):
            """Whether a SQL file is a migration of a Prisma schema the engine
            read: <dir>/migrations/<name>/migration.sql beside the
            migration_lock.toml Prisma Migrate writes, with a read schema
            in <dir>. Prisma's schema is the current state, so its keys
            stand for these migrations, including the ones later dropped."""
            parts = path.split("/")
            if len(parts) < 3 or parts[-3] != "migrations":
                return False
            base = "/".join(parts[:-3])
            if not (root / base / "migrations" / "migration_lock.toml").is_file():
                return False
            prefix = f"{base}/" if base else ""
            return any(f.startswith(prefix) for f in prisma_read.engines)

        migration_sets, table_sets = defaultdict(list), defaultdict(list)
        foreign_keys_dropped, foreign_key_drops_unmatched = 0, []
        rollbacks, changes_of, ddl_read = [], {}, []
        # (migration set, table or None for every table) of an ALTER TABLE
        # no dialect parses: those tables' columns are not known.
        columns_unknown, columns_unparsed = set(), []

        def read_keys(path, content, folder=None):
            """Queue a SQL file's foreign keys and drops for the replay of
            its migration set (``folder`` when given)."""
            keys, unparsed = extract_foreign_keys(path, content)
            changes, changes_unparsed = changes_of[path]
            migration_sets[folder or migration_set(path, parallel)].append(
                (path, keys, changes)
            )
            foreign_keys_unparsed.extend(
                (path, line) for line in sorted({*unparsed, *changes_unparsed})
            )

        sql_paths = list(_sql_files(root, include, exclude))
        parallel = parallel_migration_folders(sql_paths)
        for path in sql_paths:
            content = (root / path).read_bytes()
            digests[path] = sha256(content).hexdigest()
            found = extract_ddl(path, content)
            if found is None:
                unreadable.append(path)
            elif is_rollback_migration(path):
                # A rollback (down) migration is not part of the schema the
                # migrations build: neither its tables nor its keys are read.
                rollbacks.append(path)
                ddl_read.extend(found)
            else:
                ddl_read.extend(found)
                sql_queries.extend(extract_sql_queries(path, content) or ())
                changes_of[path] = extract_schema_changes(path, content)
                column_changes, alters_unparsed = extract_column_changes(path, content)
                folder = posixpath.dirname(path)
                drizzle = (root / folder / "meta" / "_journal.json").is_file()
                key = folder if drizzle else migration_set(path, parallel)
                table_sets[key].append(
                    (path, found, changes_of[path][0] + column_changes)
                )
                for line, altered in alters_unparsed:
                    columns_unknown.add((key, altered))
                    columns_unparsed.append((path, line))
                if drizzle:
                    # drizzle-kit's own record of the schema after the last
                    # migration gives the keys (below), not each migration.
                    drizzle_folders.setdefault(folder, []).append((path, content))
                    continue
                if prisma_migrations(path):
                    foreign_keys_superseded["prisma"] += 1
                    continue
                read_keys(path, content)
        for folder, migrations in sorted(drizzle_folders.items()):
            snapshot, keys = drizzle_foreign_keys(root, folder)
            if snapshot is not None:
                drizzle_keys.extend(keys)
                continue
            # Without the last snapshot the state is unknown: each migration
            # is replayed as any migration set is, and the warning says so.
            drizzle_unread.append(keys)
            for path, content in migrations:
                read_keys(path, content, folder)
        tables_dropped = tables_renamed = 0
        for key, files in sorted(table_sets.items()):
            tables, dropped, renamed = replay_tables(files)
            if (key, None) in columns_unknown:
                tables = [replace(t, columns_read=False) for t in tables]
            tables = [
                replace(t, columns_read=False)
                if (key, t.name) in columns_unknown
                else t
                for t in tables
            ]
            ddl.extend(tables)
            tables_dropped += dropped
            tables_renamed += renamed
        for _, files in sorted(migration_sets.items()):
            keys, dropped, unmatched = replay_foreign_keys(files)
            foreign_keys.extend(keys)
            foreign_keys_dropped += dropped
            foreign_key_drops_unmatched.extend(unmatched)
        sources, changed, partial_scripts = [], [], []
        for coverage in result.coverage:
            if (
                coverage.status == "partial"
                and coverage.language in ("javascript", "typescript")
                and not _is_script_test(coverage.file)
            ):
                # Read only where a SCIP index confirms each call (Kysely).
                partial_scripts.append(coverage)
            if coverage.status != "analyzed" or _is_test_source(coverage.file):
                continue
            try:
                content = (root / coverage.file).read_bytes()
            except OSError:
                changed.append(coverage.file)
                continue
            if sha256(content).hexdigest() != coverage.digest:
                changed.append(coverage.file)
                continue
            # A Vue component is read as its script blocks.
            sources.append(
                (
                    coverage.file,
                    coverage.language,
                    *script_source(coverage.file, content),
                )
            )
        if changed:
            raise ValueError(
                "Files changed during analysis: " + ", ".join(sorted(changed))
            )
        parsers = {}
        trees, python_trees, script_trees, go_trees, ruby_trees = [], [], [], [], []
        php_trees = []
        for file, language, grammar, content in sources:
            if language in ("ruby", "php") and _is_ruby_test(file):
                continue
            if language == "go" and file.endswith("_test.go"):
                continue
            if language in ("javascript", "typescript") and _is_script_test(file):
                continue
            suffix = ".tsx" if grammar == ".tsx" else ""
            if (language, suffix) not in parsers:
                parsers[language, suffix] = make_parser(language, suffix)
            tree = parse_source(parsers[language, suffix], language, suffix, content)
            {
                "java": trees,
                "python": python_trees,
                "go": go_trees,
                "ruby": ruby_trees,
                "php": php_trees,
            }.get(language, script_trees).append((file, content, tree))
        # Alembic revisions build their tables as SQL migrations do, in the
        # order their down_revision ids chain them, per versions folder.
        alembic_folders = defaultdict(list)
        for file, content, tree in python_trees:
            revision = extract_alembic(tree, content, file)
            if revision is not None:
                alembic_folders[posixpath.dirname(file)].append(revision)
        # Go: the type checker's facts. The tree-sitter rules read SQL calls
        # only in files it did not check and at calls it could not type, and
        # TableName literals in files importing a SQL package everywhere.
        facts = gofacts.collect(
            root,
            [file for file, _, _ in go_trees if file.endswith(".go")],
            [
                c.manifest.rpartition("/")[0]
                for c in scan.components
                if c.kind == "go_module"
            ],
        )
        # Schema statements Go code runs (a migration list written in code)
        # build tables as SQL migration files do, per directory.
        go_migrations = go_code_migrations(facts.calls)
        for _, files in sorted(go_migrations.items()):
            tables, dropped, renamed = replay_tables(
                [(file, created, changes) for file, created, changes, _, _ in files]
            )
            ddl.extend(tables)
            tables_dropped += dropped
            tables_renamed += renamed
            # Their foreign keys, replayed with their drops as a SQL
            # migration set's are.
            keys, dropped, unmatched = replay_foreign_keys(
                [(file, keys, drops) for file, _, _, keys, drops in files]
            )
            code_keys.extend(keys)
            foreign_keys_dropped += dropped
            foreign_key_drops_unmatched.extend(unmatched)
        # Knex schema builder migrations, written out as SQL and replayed
        # per directory as SQL migration files are.
        knex_constants = _script_module_constants(result, script_trees)
        # Identifier mappers a Node package configures for its Knex
        # instances (objection's knexSnakeCaseMappers): the package's
        # queries and migrations name tables and columns through them.
        node_packages = {
            path.rpartition("/")[0]
            for path in _sql_files(root, include, exclude, "package.json")
            if path.endswith("package.json")
        }

        def package_of(path):
            directory = path.rpartition("/")[0]
            while directory not in node_packages and directory:
                directory = directory.rpartition("/")[0]
            return directory

        package_mappers = defaultdict(set)
        kysely_package_mappers = defaultdict(set)
        for file, content, tree in script_trees:
            options = knex_identifier_mapper(tree, content)
            if options is not None:
                package_mappers[package_of(file)].add(options)
            options = kysely_identifier_mapper(tree, content)
            if options is not None:
                kysely_package_mappers[package_of(file)].add(options)
        # A package configuring two different mappers fixes neither.
        knex_mappers = {
            package: next(iter(found))
            for package, found in package_mappers.items()
            if len(found) == 1
        }
        kysely_mappers = {
            package: next(iter(found))
            for package, found in kysely_package_mappers.items()
            if len(found) == 1
        }
        knex_migrations = defaultdict(list)
        knex_schema_files = set()
        for file, content, tree in script_trees:
            statements = extract_knex_schema(
                tree,
                content,
                file,
                knex_constants.get(file),
                knex_mappers.get(package_of(file)),
            )
            reader = "knex-schema"
            if not statements:
                statements = extract_kysely_schema(
                    tree, content, file, kysely_mappers.get(package_of(file))
                )
                reader = "kysely-schema"
            if statements:
                created, changes = knex_schema_ddl(file, statements, reader)
                knex_schema_files.update((file, t.name.lower()) for t in created)
                knex_migrations[posixpath.dirname(file)].append(
                    (file, created, changes)
                )
        for _, files in sorted(knex_migrations.items()):
            tables, dropped, renamed = replay_tables(files)
            ddl.extend(tables)
            tables_dropped += dropped
            tables_renamed += renamed
        for _, revisions in sorted(alembic_folders.items()):
            ordered = list(enumerate(alembic_order(revisions)))
            tables, dropped, renamed = replay_tables(
                [(f"{index:08d}", r.tables, r.changes) for index, r in ordered]
            )
            ddl.extend(tables)
            tables_dropped += dropped
            tables_renamed += renamed
            keys, dropped, unmatched = replay_foreign_keys(
                [
                    (
                        f"{index:08d}",
                        r.keys,
                        [
                            c
                            for c in r.changes
                            if isinstance(c, (ForeignKeyDrop, TableRename))
                        ],
                    )
                    for index, r in ordered
                ]
            )
            code_keys.extend(keys)
            foreign_keys_dropped += dropped
            foreign_key_drops_unmatched.extend(unmatched)
        constants, seen = {}, set()
        for _, content, tree in trees:
            for qualified, fields in java_constants(tree, content).items():
                if qualified in seen:
                    constants.pop(qualified, None)
                else:
                    seen.add(qualified)
                    constants[qualified] = fields
        mappings, repositories = [], []
        for file, content, tree in trees:
            found = extract_java(tree, content, file, result.definitions, constants)
            mappings.extend(found[0])
            repositories.extend(found[1])
        # A class name mapped in two files gives no entity.
        entities = {}
        for mapping in mappings:
            if mapping.member is None:
                entities.setdefault(mapping.entity, []).append(mapping)
        resolved, counts = [], {"linked": 0, "not_an_entity": 0}
        for repository in repositories:
            target = next(
                (
                    entities[c][0]
                    for c in repository.candidates
                    if len(entities.get(c, ())) == 1
                ),
                None,
            )
            if target is None:
                counts["not_an_entity"] += 1
            else:
                counts["linked"] += 1
                resolved.append((repository, target))
        self.last_facts = (result, ddl, mappings, repositories, resolved)
        files = []

        definitions = {d.id: d for d in result.definitions}
        tables, nodes, relationships, symbols = {}, [], [], {}
        prefixed_counts = Counter()
        column_nodes = {}
        # {table qualified name: its columns}, for tables whose columns
        # are all known.
        table_columns = {}

        # Links to a table named after a prefix the code does not fix
        # (``tablePrefix + "blocks"``), kept until every declared table is
        # known (below, before the tables are merged).
        prefixed_links = []

        def table(path, name):
            if name.startswith("\x00"):
                return ("prefixed", scope(path), name[1:])
            key = (scope(path), name)
            if key not in tables:
                tables[key] = NodeData(
                    ["DbTable", "Contract"],
                    {
                        "qualified_name": table_name(repo_url, *key),
                        "repo_url": repo_url,
                        "name": name,
                        "display_name": name,
                        "protocol": "sql",
                        "scope": key[0],
                    },
                )
            return tables[key].properties["qualified_name"]

        catalogs = {}

        def catalog(name):
            """The node of a database system catalog SQL reads
            (``Statement.catalogs``): a table the database itself declares,
            one per name for the repository."""
            if name not in catalogs:
                catalogs[name] = NodeData(
                    ["DbTable", "Contract"],
                    {
                        "qualified_name": f"{repo_url}::db-catalog::{name}",
                        "repo_url": repo_url,
                        "name": name,
                        "display_name": name,
                        "protocol": "sql",
                        "catalog": True,
                    },
                )
            return catalogs[name].properties["qualified_name"]

        def symbol(definition_id):
            d = definitions[definition_id]
            name = f"{repo_url}::{d.file}::{d.symbol}::{d.id}"
            if definition_id not in symbols:
                symbols[definition_id] = NodeData(
                    [d.kind, "Symbol"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "definition_id": d.id,
                        "file_path": d.file,
                        "name": d.symbol,
                        "display_name": d.symbol,
                        "kind": d.kind,
                        "start_line": d.line,
                        "end_line": d.end_line,
                        "column": d.column,
                        "end_column": d.end_column,
                        "coordinate_encoding": d.coordinate_encoding,
                    },
                )
            return [d.kind, "Symbol"], name

        edges_linked = set()

        def link(kind, source, target, rule, extra, labels=("DbTable", "Contract")):
            if isinstance(target, tuple):
                prefixed_links.append((kind, source, target, rule, extra, labels))
                return
            # One fact found twice (a string with several folded values, two
            # calls of a chain naming one model) is one edge.
            identity = json.dumps(
                [kind, source[1], target, extra, rule.rule_id],
                sort_keys=True,
                default=str,
            )
            if identity in edges_linked:
                return
            edges_linked.add(identity)
            relationships.append(
                RelationshipData(
                    kind,
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    list(labels),
                    {"qualified_name": target, "repo_url": repo_url},
                    {**extra, **_evidence(rule)},
                )
            )

        repository_name = f"{repo_url}::repository"
        for path in sorted(
            {d.file for d in ddl_read}
            | {d.file for d in ddl if d.reader not in CODE_TABLE_RULES}
            | {
                file
                for d in ddl
                if d.columns_read and d.reader not in CODE_TABLE_RULES
                for _, file, _ in d.columns
            }
            | {m.file for m in prisma}
            | {m.file for m in mapper_statements}
            | {c.file for c in doctrine_mapped}
            | {
                q.file
                for q in sql_queries
                if q.statement.reads or q.statement.writes or q.statement.catalogs
            }
        ):
            file_name = f"{repo_url}::{path}::file"
            files.append(
                NodeData(
                    ["File"],
                    {
                        "qualified_name": file_name,
                        "repo_url": repo_url,
                        "path": path,
                        "file_path": path,
                        "name": path,
                        "language": "prisma"
                        if path.endswith(".prisma")
                        else "xml"
                        if path.endswith(".xml")
                        else "sql",
                        "file_sha256": digests[path],
                    },
                )
            )
            relationships.append(
                RelationshipData(
                    "CONTAINS",
                    ["Repository"],
                    {"qualified_name": repository_name, "repo_url": repo_url},
                    ["File"],
                    {"qualified_name": file_name, "repo_url": repo_url},
                    _evidence(CONTAINS_RULE),
                )
            )

        def declare_table(item):
            """DECLARES (and HAS_COLUMN, with each column's DECLARES) of a
            table a schema file, a migration or code declares."""
            link(
                "DECLARES",
                (["File"], f"{repo_url}::{item.file}::file"),
                table(item.file, item.name),
                CODE_TABLE_RULES.get(item.reader, (DDL_RULE,))[0],
                {"line": item.line, **({"schema": item.schema} if item.schema else {})},
            )
            if not item.columns_read:
                return
            owner = table(item.file, item.name)
            tables[(scope(item.file), item.name)].properties["columns_read"] = True
            table_columns.setdefault(owner, tuple(c for c, _, _ in item.columns))
            for column, file, line in item.columns:
                name = f"{owner}::column::{column}"
                column_nodes.setdefault(
                    name,
                    NodeData(
                        ["DbColumn", "Contract"],
                        {
                            "qualified_name": name,
                            "repo_url": repo_url,
                            "name": f"{item.name}.{column}",
                            "display_name": f"{item.name}.{column}",
                            "table": item.name,
                            "column": column,
                            "protocol": "sql",
                            "scope": scope(item.file),
                        },
                    ),
                )
                relationships.append(
                    RelationshipData(
                        "HAS_COLUMN",
                        ["DbTable", "Contract"],
                        {"qualified_name": owner, "repo_url": repo_url},
                        ["DbColumn", "Contract"],
                        {"qualified_name": name, "repo_url": repo_url},
                        _evidence(TABLE_COLUMN_RULE),
                    )
                )
                relationships.append(
                    RelationshipData(
                        "DECLARES",
                        ["File"],
                        {
                            "qualified_name": f"{repo_url}::{file}::file",
                            "repo_url": repo_url,
                        },
                        ["DbColumn", "Contract"],
                        {"qualified_name": name, "repo_url": repo_url},
                        {
                            "line": line,
                            **_evidence(
                                CODE_TABLE_RULES.get(
                                    item.reader, (None, DDL_COLUMN_RULE)
                                )[1]
                            ),
                        },
                    )
                )

        for item in sorted(set(ddl), key=lambda d: (d.file, d.line, d.name)):
            declare_table(item)

        def foreign_key(file, line, owner, referenced, columns, to, on_delete, rule):
            link(
                "REFERENCES_TABLE",
                (["DbTable", "Contract"], table(file, table_key(owner))),
                table(file, table_key(referenced)),
                rule,
                {
                    "file_path": file,
                    "line": line,
                    "columns": list(columns),
                    "referenced_columns": list(to),
                    **({"on_delete": on_delete} if on_delete else {}),
                },
            )

        for keys, rule in (
            (foreign_keys, SQL_FOREIGN_KEY_RULE),
            (drizzle_keys, DRIZZLE_FOREIGN_KEY_RULE),
        ):
            for key in sorted(set(keys), key=lambda k: (k.file, k.line, k.table)):
                foreign_key(
                    key.file,
                    key.line,
                    key.table,
                    key.references,
                    key.columns,
                    key.referenced_columns,
                    key.on_delete,
                    rule,
                )
        mapped = {}
        for mapping in mappings:
            if len(entities.get(mapping.entity, ())) != 1:
                continue
            target = table(mapping.file, mapping.name)
            if mapping.member is None:
                mapped[mapping.entity] = target
            link(
                "MAPS_TO",
                symbol(mapping.entity_id),
                target,
                JOIN_RULE
                if mapping.member is not None
                else TABLE_RULE
                if mapping.explicit
                else DEFAULT_RULE,
                {
                    "line": mapping.line,
                    "column": mapping.column,
                    **({"member": mapping.member} if mapping.member else {}),
                },
            )
        for repository, entity in resolved:
            source = symbol(repository.repository_id)
            for kind in ("READS", "WRITES") if repository.writes else ("READS",):
                link(
                    kind,
                    source,
                    mapped[entity.entity],
                    REPOSITORY_RULE,
                    {
                        "entity": entity.entity,
                        "line": repository.line,
                        "column": repository.column,
                    },
                )
        references = ScipReferences(result, scip_indexes, root)
        # Django models, their tables and the manager calls that use them.
        labels = {}
        for file, content, tree in python_trees:
            if file.rpartition("/")[2] == "apps.py":
                label = app_config_label(tree, content)
                if label:
                    labels[file.rpartition("/")[0]] = label
        models, accesses = [], []
        for file, content, tree in python_trees:
            found = extract_django(tree, content, file, result.definitions)
            models.extend(found[0])
            accesses.extend(found[1])
        models, library_counts = _library_model_bases(root, models, references)
        model_tables, m2m = resolve_django(models, labels)
        by_id = {m.model_id: m for m in models}
        django_by_model = {}
        for model_id, (name, how) in sorted(model_tables.items()):
            model = by_id[model_id]
            target = table(model.file, name)
            if not model.proxy:
                link(
                    "MAPS_TO",
                    symbol(model_id),
                    target,
                    DJANGO_TABLE_RULE if how == "explicit" else DJANGO_DEFAULT_RULE,
                    {"line": model.line, "column": model.column},
                )
            django_by_model[model_id] = target
        for model_id, field, name in m2m:
            model = by_id[model_id]
            link(
                "MAPS_TO",
                symbol(model_id),
                table(model.file, name),
                DJANGO_M2M_RULE,
                {"line": model.line, "column": model.column, "member": field},
            )
        coverage_by_file = {c.file: c for c in result.coverage}
        file_nodes = {}

        def code(file, caller_id):
            """The declaration that holds a use, else its file."""
            if caller_id is not None:
                return symbol(caller_id)
            name = f"{repo_url}::{file}::file"
            if file not in file_nodes:
                coverage = coverage_by_file[file]
                file_nodes[file] = NodeData(
                    ["File"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "path": file,
                        "file_path": file,
                        "name": file,
                        "language": coverage.language,
                        "file_sha256": coverage.digest,
                    },
                )
            return ["File"], name

        # A manager call's model is the class a scip-python index resolves
        # its written name to; a file no index covers is not read.
        django_trees = {file: (content, tree) for file, content, tree in python_trees}
        django_by_label = {}
        for model_id, target in django_by_model.items():
            model = by_id[model_id]
            label = model.app_label or django_app(model.file, labels)[1]
            django_by_label.setdefault((label, model.name), set()).add(target)

        types_in_file = defaultdict(list)
        for d in result.definitions:
            if d.kind in ("Class", "Struct"):
                types_in_file[d.file].append(d)

        def type_at(file, line):
            """The innermost class or struct of ``file`` declared over
            ``line``, or None."""
            found = [
                d for d in types_in_file.get(file, ()) if d.line <= line <= d.end_line
            ]
            return min(found, key=lambda d: d.end_line - d.line).id if found else None

        def column_for(target, name, owner_file, rule, counts, field, line):
            """The DbColumn of table ``target`` an ORM field names ``name``:
            the table's column where migrations give its columns (None, and
            counted, when they have no such column), else one declared by
            the field (``line`` of ``owner_file``; None for an implicit
            column)."""
            known = table_columns.get(target)
            if known is not None:
                column = (
                    name
                    if name in known
                    else next((c for c in known if c.lower() == name.lower()), None)
                )
                if column is None:
                    counts["not_a_table_column"] += 1
                    return None
            else:
                column = name
            column_target = f"{target}::column::{column}"
            if known is None and column_target not in column_nodes:
                table_label = target.rsplit("::", 1)[-1]
                column_nodes[column_target] = NodeData(
                    ["DbColumn", "Contract"],
                    {
                        "qualified_name": column_target,
                        "repo_url": repo_url,
                        "name": f"{table_label}.{column}",
                        "display_name": f"{table_label}.{column}",
                        "table": table_label,
                        "column": column,
                        "protocol": "sql",
                        "scope": scope(owner_file),
                    },
                )
                link(
                    "HAS_COLUMN",
                    (["DbTable", "Contract"], target),
                    column_target,
                    rule,
                    {"field": field},
                    labels=("DbColumn", "Contract"),
                )
                if line is not None:
                    link(
                        "DECLARES",
                        (["File"], f"{repo_url}::{owner_file}::file"),
                        column_target,
                        rule,
                        {"line": line, "field": field},
                        labels=("DbColumn", "Contract"),
                    )
                counts["columns_declared"] += 1
            counts["columns"] += 1
            holder = None if line is None else type_at(owner_file, line)
            if holder is not None:
                # The class or struct whose field is the column: a payload
                # type built from it (an HTTP route's or message's) holds
                # the column too.
                link(
                    "MAPS_COLUMN",
                    symbol(holder),
                    column_target,
                    rule,
                    {"line": line, "field": field},
                    labels=("DbColumn", "Contract"),
                )
            return column_target

        def python_direction(node, counts):
            """The column edges of a Python attribute access at ``node``;
            None to leave it to the call-key rules."""
            kinds = ("READS_COLUMN",)
            if node is None:
                return kinds
            access = node.parent
            holder = access.parent if access is not None else None
            if (
                access is not None
                and access.type == "keyword_argument"
                and access.child_by_field_name("name") == node
            ):
                # A keyword the index resolves to the field (a synthesized
                # __init__): read as a call key.
                counts["keyword_sites"] += 1
                return None
            if (
                access is not None
                and access.type == "attribute"
                and holder is not None
                and holder.child_by_field_name("left") == access
            ):
                if holder.type == "assignment":
                    kinds = ("WRITES_COLUMN",)
                elif holder.type == "augmented_assignment":
                    # ``x.f += 1`` reads the value it writes.
                    kinds = ("READS_COLUMN", "WRITES_COLUMN")
            elif (
                access is not None
                and access.type == "attribute"
                and holder is not None
                and holder.type == "pair"
                and holder.child_by_field_name("key") == access
            ):
                # ``update(User).values({User.name: x})``.
                call = holder.parent
                while call is not None and call.type in (
                    "dictionary",
                    "list",
                    "argument_list",
                ):
                    call = call.parent
                function = (
                    call.child_by_field_name("function")
                    if call is not None and call.type == "call"
                    else None
                )
                if (
                    function is not None
                    and function.type == "attribute"
                    and function.child_by_field_name("attribute").text
                    in (b"values", b"update")
                ):
                    kinds = ("WRITES_COLUMN",)
            return kinds

        def link_field_accesses(
            field_at,
            field_name,
            trees,
            rule,
            counts,
            direction=python_direction,
            held=None,
        ):
            """READS_COLUMN/WRITES_COLUMN edges of the attribute accesses the
            index resolves to an ORM field (``field_at``: the field's
            definition site -> {table: DbColumn}). An assignment writes, an
            augmented assignment reads and writes, a key of a dict passed to
            ``values()`` or ``update()`` writes; any other access reads.
            ``held(node)`` tells a write that only changes the object in
            memory, for a library that stores it only when the object is
            then handed to a save: the edge says ``until_saved`` and is kept
            only where the object reaches one (``saved_field_writes``).
            Returns the sites linked."""
            sites = set()
            if not field_at:
                return sites
            owners_by_file = defaultdict(list)
            for d in result.definitions:
                owners_by_file[d.file].append(d)
            for file, line, column, site in references.references_to(field_at):
                holders = field_at[site]
                if len(holders) != 1:
                    counts["accesses_unattributed"] += 1
                    for name in holders.values():
                        if name in column_nodes:
                            column_nodes[name].properties["reads_unattributed"] = True
                    continue
                entry = trees.get(file)
                node = (
                    entry[1].root_node.descendant_for_point_range(
                        (line - 1, column), (line - 1, column)
                    )
                    if entry is not None
                    else None
                )
                kinds = direction(node, counts)
                if kinds is None:
                    continue
                sites.add((file, line, column))
                tool, receipt = references.tool(file)
                in_memory = held is not None and held(node)
                statement = node if in_memory else None
                while statement is not None and not (
                    statement.type.endswith("statement")
                    or statement.type.endswith("declaration")
                    or statement.type == "assignment"
                ):
                    statement = statement.parent
                for kind in kinds:
                    counts["writes" if kind == "WRITES_COLUMN" else "reads"] += 1
                    link(
                        kind,
                        code(file, _owner_at(owners_by_file[file], file, line, column)),
                        next(iter(holders.values())),
                        rule,
                        {
                            "line": line,
                            "column": column,
                            "field": field_name[site],
                            "indexer": tool,
                            "receipt": receipt,
                            **(
                                {
                                    "until_saved": True,
                                    "statement_line": (
                                        statement.start_point.row + 1
                                        if statement is not None
                                        else line
                                    ),
                                }
                                if in_memory and kind == "WRITES_COLUMN"
                                else {}
                            ),
                        },
                        labels=("DbColumn", "Contract"),
                    )
            return sites

        # Django model fields: their columns by Django's own naming, the
        # accesses the index resolves to them, and the lookups and field
        # names of manager calls and model constructors.
        django_columns_counts = Counter()
        django_models, django_field_at = {}, defaultdict(dict)
        django_field_name = {}
        models_by_name = defaultdict(list)
        for model in models:
            models_by_name[model.name].append(model)

        def django_model_named(name, file):
            found = models_by_name.get(name, [])
            own = [m for m in found if scope(m.file) == scope(file)]
            found = own or found
            return found[0] if len(found) == 1 else None

        def django_fields(model, seen=()):
            """The fields of a model and of the abstract models it extends,
            the model's own last."""
            found = []
            for base in model.bases:
                parent = django_model_named(base, model.file)
                if (
                    parent is not None
                    and parent.abstract
                    and parent.model_id not in seen
                ):
                    found += django_fields(parent, seen + (model.model_id,))
            return found + [(model, f) for f in model.fields]

        django_planned, django_requests = [], set()
        for model_id, target in sorted(django_by_model.items(), key=str):
            model = by_id[model_id]
            if model.proxy:
                continue
            fields = {}
            for owner, field in django_fields(model):
                fields[field.name] = (owner, field)
            concrete_parent = any(
                (p := django_model_named(b, model.file)) is not None and not p.abstract
                for b in model.bases
            )
            entry = django_models.setdefault(
                target, {"fields": {}, "pk": None, "reverse": {}}
            )
            primary = next((n for n, (_, f) in fields.items() if f.primary), None)
            entry["pk"] = primary or ("id" if not concrete_parent else None)
            for name, (owner, field) in fields.items():
                related = None
                if field.target is not None:
                    other = (
                        model
                        if field.target == "self"
                        else django_model_named(field.target, owner.file)
                    )
                    if other is not None:
                        related = django_by_model.get(other.model_id)
                entry["fields"][name] = (None, related)
                if field.kind in DJANGO_NO_COLUMN:
                    continue
                request = (field.kind, field.name, field.db_column)
                django_requests.add(request)
                django_planned.append((target, owner, field, request))
            if primary is None and not concrete_parent:
                django_requests.add(("AutoField", "id", None))
                django_planned.append((target, model, None, ("AutoField", "id", None)))
        django_names, django_unread = django_column_names(root, django_requests)
        if not django_planned:
            django_unread = None
        if django_unread:
            django_columns_counts["naming_unread"] = len(django_planned)
        django_keys_found = []
        for target, owner, field, request in django_planned:
            name = django_names.get(request)
            if name is None:
                continue
            if field is not None and field.kind in DJANGO_FOREIGN_KEYS:
                related = django_models[target]["fields"].get(field.name, (None, None))[
                    1
                ]
                if related is not None:
                    django_keys_found.append(
                        (target, related, name, owner.file, field.line)
                    )
            column_target = column_for(
                target,
                name,
                owner.file,
                DJANGO_COLUMN_RULE,
                django_columns_counts,
                request[1],
                field.line if field is not None else None,
            )
            if column_target is None:
                continue
            entry = django_models[target]
            entry["fields"][request[1]] = (
                column_target,
                entry["fields"].get(request[1], (None, None))[1],
            )
            if field is not None:
                site = (owner.file, field.line, field.column)
                django_field_at[site][target] = column_target
                django_field_name[site] = field.name
        for target, related, name, file, line in django_keys_found:
            pk = django_models.get(related, {}).get("pk")
            pk_column = (django_models[related]["fields"].get(pk) or (None,))[0]
            link(
                "REFERENCES_TABLE",
                (["DbTable", "Contract"], target),
                related,
                DJANGO_FOREIGN_KEY_RULE,
                {
                    "file_path": file,
                    "line": line,
                    "columns": [name],
                    "referenced_columns": [
                        str(pk_column).rpartition("::")[2] if pk_column else "id"
                    ],
                },
            )
        # A reverse relation's lookup name: related_query_name, else
        # related_name, else the model's name in lower case.
        django_related_query = {}
        for target, owner, field, request in django_planned:
            if field is not None and field.related_query:
                django_related_query[(target, field.name)] = field.related_query
        for target, entry in django_models.items():
            for name, (column, related) in entry["fields"].items():
                if column is not None and related in django_models:
                    model_name = django_related_query.get((target, name)) or next(
                        (
                            by_id[m].name.lower()
                            for m, t in django_by_model.items()
                            if t == target and not by_id[m].proxy
                        ),
                        None,
                    )
                    if model_name and "%" not in model_name and model_name != "+":
                        django_models[related]["reverse"].setdefault(
                            model_name, (target, name)
                        )

        # Attribute accesses the index resolves to a field.
        def assigned_attribute(node):
            """Whether the access at ``node`` is the target of an assignment
            (``obj.field = v``, ``obj.field += v``): a Django model instance
            stores it only on ``save()``."""
            access = node.parent if node is not None else None
            holder = access.parent if access is not None else None
            return (
                holder is not None
                and holder.type in ("assignment", "augmented_assignment")
                and holder.child_by_field_name("left") == access
            )

        django_sites = link_field_accesses(
            django_field_at,
            django_field_name,
            django_trees,
            DJANGO_COLUMN_ACCESS_RULE,
            django_columns_counts,
            held=assigned_attribute,
        )

        def django_keys(file, keyed, method):
            owners = list(_of_file(result.definitions, file))
            for key, name, sets, line, column in keyed.uses:
                if (file, line, column) in django_sites:
                    continue
                django_columns_counts["call_keys"] += 1
                link(
                    "WRITES_COLUMN" if sets else "READS_COLUMN",
                    code(file, _owner_at(owners, file, line, column)),
                    django_models[key]["fields"][name][0],
                    DJANGO_COLUMN_KEY_RULE,
                    {"line": line, "column": column, "method": method, "field": name},
                    labels=("DbColumn", "Contract"),
                )

        # Tortoise ORM models, their columns and queries.
        tortoise_counts = {
            "models": 0,
            "linked": 0,
            "not_a_model": 0,
            "columns_read": 0,
            "columns": 0,
            "columns_declared": 0,
            "not_a_table_column": 0,
        }
        tortoise_classes, tortoise_accesses = [], []
        for file, content, tree in python_trees:
            found = extract_tortoise(tree, content, file, result.definitions)
            tortoise_classes.extend(found[0])
            tortoise_accesses.extend(found[1])
        tortoise_named = defaultdict(list)
        for c in tortoise_classes:
            tortoise_named[c.name].append(c)

        def tortoise_chain(c, seen=()):
            """The classes from ``c`` up to tortoise's Model, or None when
            its bases do not lead there through classes of one name each."""
            if "tortoise" in c.bases:
                return [c]
            if len(seen) > 8:
                return None
            for base in c.bases:
                found = tortoise_named.get(base, [])
                if len(found) == 1 and found[0] not in seen:
                    rest = tortoise_chain(found[0], (*seen, c))
                    if rest is not None:
                        return [c, *rest]
            return None

        tortoise_models = {}
        for c in tortoise_classes:
            lineage = tortoise_chain(c)
            if lineage is None or c.abstract or len(tortoise_named[c.name]) != 1:
                continue
            name = c.table or c.name.lower()
            target = table(c.file, name)
            tortoise_counts["models"] += 1
            link(
                "MAPS_TO",
                code(c.file, c.model_id),
                target,
                TORTOISE_TABLE_RULE if c.table else TORTOISE_DEFAULT_RULE,
                {"model": c.name, "line": c.line, "column": c.column},
            )
            fields = {}
            for owner in reversed(lineage):
                for field, column, _ in owner.fields:
                    fields[field] = (owner, column)
            if not any(primary for o in lineage for _, _, primary in o.fields):
                fields.setdefault("id", (None, "id"))
            columns = {}
            for field, (owner, column) in fields.items():
                found = column_for(
                    target,
                    column,
                    (owner or c).file,
                    TORTOISE_COLUMN_RULE,
                    tortoise_counts,
                    field,
                    None if owner is None else c.line,
                )
                if found is not None:
                    columns[field] = found
                    if column != field:
                        columns[column] = found
            tortoise_models[c.name] = (target, columns)
        for access in tortoise_accesses:
            model = tortoise_models.get(access.model)
            if model is None:
                tortoise_counts["not_a_model"] += 1
                continue
            tortoise_counts["linked"] += 1
            target, columns = model
            source = code(access.file, access.caller_id)
            extra = {
                "model": access.model,
                "line": access.line,
                "column": access.column,
            }
            for kind, used in (("READS", access.reads), ("WRITES", access.writes)):
                if used:
                    link(kind, source, target, TORTOISE_QUERY_RULE, extra)
            for field, sets in access.keys:
                column = columns.get(field)
                if column is None:
                    continue
                tortoise_counts["columns_read"] += 1
                link(
                    "WRITES_COLUMN" if sets else "READS_COLUMN",
                    source,
                    column,
                    TORTOISE_QUERY_RULE,
                    {**extra, "field": field},
                    labels=("DbColumn", "Contract"),
                )
        # peewee models, their columns and queries.
        peewee_counts = {
            "models": 0,
            "linked": 0,
            "not_a_model": 0,
            "columns_read": 0,
            "table_function": 0,
            "columns": 0,
            "columns_declared": 0,
            "not_a_table_column": 0,
        }
        peewee_classes, peewee_uses = [], []
        for file, content, tree in python_trees:
            found = extract_peewee(tree, content, file, result.definitions)
            peewee_classes.extend(found[0])
            peewee_uses.extend(found[1])
        peewee_named = defaultdict(list)
        for c in peewee_classes:
            peewee_named[c.name].append(c)

        def peewee_chain(c, seen=()):
            """The classes from ``c`` up to a peewee model class, or None
            when its bases do not lead there through classes of one name
            each."""
            if any(b.startswith("peewee") for b in c.bases):
                return [c]
            if len(seen) > 8:
                return None
            for base in c.bases:
                found = peewee_named.get(base, [])
                if len(found) == 1 and found[0] not in seen:
                    rest = peewee_chain(found[0], (*seen, c))
                    if rest is not None:
                        return [c, *rest]
            return None

        peewee_lineages = {
            c.name: lineage
            for c in peewee_classes
            if len(peewee_named[c.name]) == 1
            and (lineage := peewee_chain(c)) is not None
        }
        peewee_extended = {
            base for lineage in peewee_lineages.values() for base in lineage[0].bases
        }
        peewee_models = {}
        for name, lineage in peewee_lineages.items():
            c = lineage[0]
            own = dict(c.meta)
            inherited = {}
            for owner in reversed(lineage):
                inherited.update(owner.meta)
            if not own.get("table_name"):
                if inherited.get("table_function"):
                    peewee_counts["table_function"] += 1
                    continue
                if name in peewee_extended and not c.fields:
                    continue
            named = own.get("table_name") or peewee_table_name(
                name, inherited.get("legacy_table_names") != "False"
            )
            target = table(c.file, named)
            peewee_counts["models"] += 1
            link(
                "MAPS_TO",
                code(c.file, c.model_id),
                target,
                PEEWEE_TABLE_RULE if own.get("table_name") else PEEWEE_DEFAULT_RULE,
                {"model": name, "line": c.line, "column": c.column},
            )
            fields = {}
            for owner in reversed(lineage):
                for field, column, _ in owner.fields:
                    fields[field] = (owner, column)
            if (
                not any(primary for o in lineage for _, _, primary in o.fields)
                and "primary_key" not in inherited
                and "peewee" in lineage[-1].bases
            ):
                fields.setdefault("id", (None, "id"))
            columns = {}
            for field, (owner, column) in fields.items():
                found = column_for(
                    target,
                    column,
                    (owner or c).file,
                    PEEWEE_COLUMN_RULE,
                    peewee_counts,
                    field,
                    None if owner is None else c.line,
                )
                if found is not None:
                    columns[field] = found
            peewee_models[name] = (target, columns)
        for use in peewee_uses:
            model = peewee_models.get(use.model)
            if model is None or (
                use.through is not None and use.through not in peewee_models
            ):
                if use.field is None:
                    peewee_counts["not_a_model"] += 1
                continue
            target, columns = model
            source = code(use.file, use.caller_id)
            extra = {"model": use.model, "line": use.line, "column": use.column}
            if use.field is None:
                peewee_counts["linked"] += 1
                for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                    if used:
                        link(kind, source, target, PEEWEE_QUERY_RULE, extra)
                continue
            column = columns.get(use.field)
            if column is None:
                continue
            peewee_counts["columns_read"] += 1
            link(
                "WRITES_COLUMN" if use.writes else "READS_COLUMN",
                source,
                column,
                PEEWEE_QUERY_RULE,
                {**extra, "field": use.field},
                labels=("DbColumn", "Contract"),
            )
        django_counts = {
            "linked_scip": 0,
            "historical": 0,
            "not_a_model": 0,
            "scip_no_reference": 0,
            "no_scip_index": 0,
        }
        django_unindexed = set()
        for access in accesses:
            declared = references.declarations(
                access.file, access.line, access.column, access.model
            )
            if declared is None:
                if references.covers(access.file):
                    django_counts["scip_no_reference"] += 1
                else:
                    django_counts["no_scip_index"] += 1
                    django_unindexed.add(access.file)
                continue
            targets = sorted(
                {django_by_model[d.id] for d in declared if d.id in django_by_model},
                key=str,
            )
            historical = None
            if not targets:
                historical = django_historical_model(
                    references, django_trees, access.file, access.line, access.column
                )
                targets = sorted(django_by_label.get(historical, ()), key=str)
            if len(targets) != 1:
                django_counts["not_a_model"] += 1
                continue
            django_counts["historical" if historical else "linked_scip"] += 1
            tool, receipt = references.tool(access.file)
            source = code(access.file, access.caller_id)
            properties = {
                "model": access.model,
                "line": access.line,
                "column": access.column,
                "indexer": tool,
                "receipt": receipt,
            }
            entry = django_trees.get(access.file)
            if targets[0] in django_models and entry is not None:
                node = entry[1].root_node.descendant_for_point_range(
                    (access.line - 1, access.column), (access.line - 1, access.column)
                )
                while node is not None and not (
                    node.type == "attribute"
                    and node.child_by_field_name("attribute") is not None
                    and node.child_by_field_name("attribute").text == b"objects"
                ):
                    node = node.parent
                if node is not None:
                    chain = django_chain(node)
                    keyed = django_columns(chain, entry[0], targets[0], django_models)
                    django_keys(
                        access.file, keyed, chain[-1][0] if chain else "objects"
                    )
                    for walked, related, _, _ in keyed.loads:
                        django_columns_counts["relation_loads"] += 1
                        link(
                            "READS",
                            source,
                            related,
                            DJANGO_RELATION_LOAD_RULE,
                            {
                                "model": access.model,
                                "line": access.line,
                                "column": access.column,
                                "relation": "__".join(walked),
                                "loaded_with": targets[0],
                            },
                        )
                    properties["columns_resolved"] = keyed.complete and not keyed.rows
                    django_columns_counts["calls_resolved"] += properties[
                        "columns_resolved"
                    ]
            for kind, used in (("READS", access.reads), ("WRITES", access.writes)):
                if used:
                    link(
                        kind,
                        source,
                        targets[0],
                        DJANGO_HISTORICAL_RULE if historical else DJANGO_ACCESS_RULE,
                        properties,
                    )
        # Model(field=...) constructors the index resolves to a model.
        if django_models:
            model_names = {
                by_id[m].name for m, t in django_by_model.items() if t in django_models
            }
            for file, content, tree in python_trees:
                if not references.covers(file):
                    continue
                for call in _descendants(tree.root_node, "call"):
                    function = call.child_by_field_name("function")
                    if function is None:
                        continue
                    last = function
                    if function.type == "attribute":
                        last = function.child_by_field_name("attribute")
                    if last is None or last.type != "identifier":
                        continue
                    name = last.text.decode("utf-8", "replace")
                    if name not in model_names:
                        continue
                    declared = references.declarations(
                        file, last.start_point.row + 1, last.start_point.column, name
                    )
                    found = {
                        django_by_model[d.id]
                        for d in declared or ()
                        if d.id in django_by_model
                    }
                    if len(found) != 1 or next(iter(found)) not in django_models:
                        continue
                    keyed = django_columns(
                        (), content, next(iter(found)), django_models, call
                    )
                    django_columns_counts["constructors"] += 1
                    django_keys(file, keyed, name)
        # SQLAlchemy mapped classes, Table() declarations and their uses.
        # Where a SCIP index covers a file, a written model name links to the
        # class the index resolves it to; elsewhere to the one mapped class
        # of the repository with that name.
        sa_mappings, sa_tables, sa_accesses, sa_classes = [], [], [], []
        builder_columns = []
        sa_trees = {file: (content, tree) for file, content, tree in python_trees}
        for file, content, tree in python_trees:
            found = extract_sqlalchemy(tree, content, file, result.definitions)
            sa_mappings.extend(found[0])
            sa_tables.extend(found[1])
            sa_accesses.extend(found[2])
            sa_classes.extend(found[3])
            builder_columns.extend(found[4])
        sa_mappings.extend(
            sqlmodel_default_mappings(sa_classes, references, sa_mappings)
        )
        sa_targets, sa_by_model = {}, {}
        for mapping in sa_mappings:
            target = table(mapping.file, mapping.table)
            sa_targets.setdefault(mapping.name, []).append(target)
            sa_by_model[mapping.model_id] = target
            link(
                "MAPS_TO",
                symbol(mapping.model_id),
                target,
                SA_TABLENAME_RULE if mapping.explicit else SQLMODEL_DEFAULT_RULE,
                {"line": mapping.line, "column": mapping.column},
            )
        for item in sa_tables:
            if not item.declares:
                # SQLAlchemy's table() and PyPika's Table only name a table.
                table(item.file, item.table)
                continue
            if item.columns:
                declare_table(
                    Ddl(
                        item.file,
                        item.line,
                        item.table,
                        reader="sqlalchemy-core",
                        columns=tuple(
                            (name, item.file, line) for name, line in item.columns
                        ),
                        columns_read=True,
                    )
                )
                continue
            link(
                "DECLARES",
                code(item.file, item.owner_id),
                table(item.file, item.table),
                SA_TABLE_RULE,
                {"line": item.line, "column": item.column},
            )
        # SQLAlchemy columns: the column attributes of each mapped class,
        # with those of mixins and of single-table bases it inherits.
        sa_columns_counts = Counter()
        sa_class_by_id = {c.model_id: c for c in sa_classes}
        sa_class_by_name = defaultdict(list)
        for c in sa_classes:
            sa_class_by_name[(c.file, c.name)].append(c)

        def sa_bases(c):
            found = []
            for name, line, column, _ in c.bases:
                declared = references.declarations(
                    c.file, line, column, name.rsplit(".", 1)[-1]
                )
                found += (
                    sa_class_by_name.get((c.file, name), [])
                    if declared is None
                    else [
                        sa_class_by_id[d.id] for d in declared if d.id in sa_class_by_id
                    ]
                )
            return found

        def sa_mapped_base(c, seen=()):
            """The table of the nearest mapped class ``c`` inherits."""
            for base in sa_bases(c):
                if base.model_id in seen:
                    continue
                if base.model_id in sa_by_model:
                    return sa_by_model[base.model_id]
                found = sa_mapped_base(base, seen + (c.model_id,))
                if found is not None:
                    return found
            return None

        def sa_fields(c, target, seen=()):
            """(class, field) of ``c`` and of the bases mapped to no other
            table (mixins, single-table bases), the class's own last."""
            found = []
            for base in sa_bases(c):
                if base.model_id in seen:
                    continue
                other = sa_by_model.get(base.model_id)
                if other is not None and other != target:
                    continue  # joined inheritance: the base's table
                found += sa_fields(base, target, seen + (c.model_id,))
            return found + [(c, f) for f in c.fields]

        # A subclass without __tablename__ or a primary key of its own is a
        # single-table subclass: its queries and columns are its base's.
        for c in sa_classes:
            if c.model_id in sa_by_model or c.tablename or c.table:
                continue
            if any(f.primary for f in c.fields):
                continue
            target = sa_mapped_base(c)
            if target is not None:
                sa_by_model[c.model_id] = target
        sa_models = defaultdict(dict)  # table -> {attribute: DbColumn}
        sa_field_at, sa_field_name = defaultdict(dict), {}
        for model_id, target in sorted(sa_by_model.items(), key=str):
            c = sa_class_by_id.get(model_id)
            if c is None:
                continue
            for owner, field in sa_fields(c, target):
                if field.kind == "annotated" and not c.table:
                    continue
                column_target = column_for(
                    target,
                    field.column_name or field.name,
                    owner.file,
                    SA_COLUMN_RULE,
                    sa_columns_counts,
                    field.name,
                    field.line,
                )
                if field.references:
                    *_, referenced, referenced_column = field.references.split(".")
                    link(
                        "REFERENCES_TABLE",
                        (["DbTable", "Contract"], target),
                        table(owner.file, table_key(referenced)),
                        SA_FOREIGN_KEY_RULE,
                        {
                            "file_path": owner.file,
                            "line": field.line,
                            "columns": [field.column_name or field.name],
                            "referenced_columns": [referenced_column],
                        },
                    )
                if column_target is None:
                    continue
                sa_models[target][field.name] = column_target
                site = (owner.file, field.line, field.column)
                sa_field_at[site][target] = column_target
                sa_field_name[site] = field.name
        # Each class's attributes, with those of the joined-inheritance bases
        # it inherits (which keep their own table's columns).
        sa_attrs = {}

        def sa_class_attrs(model_id, seen=()):
            if model_id in sa_attrs:
                return sa_attrs[model_id]
            c = sa_class_by_id.get(model_id)
            target = sa_by_model.get(model_id)
            attrs = {}
            if c is not None and target is not None:
                for base in sa_bases(c):
                    if base.model_id in seen or base.model_id == model_id:
                        continue
                    other = sa_by_model.get(base.model_id)
                    if other is not None and other != target:
                        attrs.update(sa_class_attrs(base.model_id, seen + (model_id,)))
                attrs.update(sa_models.get(target, {}))
            sa_attrs[model_id] = attrs
            return attrs

        sa_sites = link_field_accesses(
            sa_field_at,
            sa_field_name,
            sa_trees,
            SA_COLUMN_ACCESS_RULE,
            sa_columns_counts,
        )

        def sa_keys(file, keys, model_id, method):
            owners = list(_of_file(result.definitions, file))
            for name, sets, line, column in keys:
                column_target = sa_class_attrs(model_id).get(name)
                if column_target is None or (file, line, column) in sa_sites:
                    if column_target is None:
                        sa_columns_counts["keys_unknown"] += 1
                    continue
                sa_columns_counts["call_keys"] += 1
                link(
                    "WRITES_COLUMN" if sets else "READS_COLUMN",
                    code(file, _owner_at(owners, file, line, column)),
                    column_target,
                    SA_COLUMN_KEY_RULE,
                    {"line": line, "column": column, "method": method, "field": name},
                    labels=("DbColumn", "Contract"),
                )

        sa_counts = {
            "linked": 0,
            "linked_scip": 0,
            "not_a_mapped_class": 0,
            "scip_not_a_mapped_class": 0,
            "instance_no_scip_index": 0,
            "instance_method_unresolved": 0,
            "instance_not_session": 0,
            "instance_type_unknown": 0,
            # Statements on a Core Table's variable, by name or through a
            # SCIP index, and Table methods on a name that is no Table.
            "core_table": 0,
            "core_table_scip": 0,
            "core_not_a_table": 0,
        }
        # SQLAlchemy Core: Table variables, where each is assigned and by
        # name.
        # Each is (table, builder): "sqlalchemy" or "pypika".
        sa_table_at, sa_table_named = {}, defaultdict(set)
        for item in sa_tables:
            if item.variable:
                target = (table(item.file, item.table), item.builder)
                sa_table_at[(item.file, item.variable_line, item.variable_column)] = (
                    target
                )
                sa_table_named[item.variable].add(target)

        def table_variable(file, line, column, name, by_name):
            """((table, builder), through SCIP) of the table variable a name
            written at ``line``/``column`` holds, or None: the one a SCIP
            index resolves the name to, else (no index covers the file and
            ``by_name``) the one table variable of the repository with that
            name."""
            places = references.definition_places(file, line, column)
            if places is not None:
                found = {sa_table_at[p] for p in places if p in sa_table_at}
                return (found.pop(), True) if len(found) == 1 else None
            found = sa_table_named.get(name, ())
            if len(found) == 1 and by_name:
                return next(iter(found)), False
            return None

        def core_table(access):
            """((table, builder), through SCIP) of the table variable an
            access names, or None: the one a SCIP index resolves the name
            to, else (no index covers the file) the one table variable of
            the repository with that name, imported into or assigned in the
            file, when no mapped class has that name."""
            if access.how not in ("statement", "query", "get", "table_method"):
                return None
            if access.held:
                # self.t, where the class assigns t one table.
                return (table(access.file, access.held[0]), access.held[1]), False
            return table_variable(
                access.file,
                access.model_line,
                access.model_column,
                access.model,
                access.bound and access.how != "get" and access.model not in sa_targets,
            )

        builder_counts = Counter()

        def builder_column(file, caller_id, target, scip, name, writes, place):
            """READS_COLUMN or WRITES_COLUMN of a column named on a table
            variable, when the table's declaration lists the column."""
            if name not in table_columns.get(target, ()):
                builder_counts[
                    "unknown" if target in table_columns else "undeclared"
                ] += 1
                return
            builder_counts["linked_scip" if scip else "linked"] += 1
            properties = dict(place)
            if scip:
                tool, receipt = references.tool(file)
                properties.update(indexer=tool, receipt=receipt)
            link(
                "WRITES_COLUMN" if writes else "READS_COLUMN",
                code(file, caller_id),
                f"{target}::column::{name}",
                BUILDER_COLUMN_SCIP_RULE if scip else BUILDER_COLUMN_RULE,
                properties,
                labels=("DbColumn", "Contract"),
            )

        for named in builder_columns:
            found = (
                ((table(named.file, named.held[0]), named.held[1]), False)
                if named.held
                else table_variable(
                    named.file,
                    named.variable_line,
                    named.variable_column,
                    named.variable,
                    named.variable not in sa_targets,
                )
            )
            if found is None:
                builder_counts["not_a_table"] += 1
                continue
            (target, builder), scip = found
            if (builder == "pypika") != (named.form == "attribute"):
                builder_counts["not_a_table"] += 1
                continue
            builder_column(
                named.file,
                named.caller_id,
                target,
                scip,
                named.name,
                named.writes,
                {
                    "table_variable": named.variable,
                    "line": named.line,
                    "column": named.column,
                },
            )

        sa_class_of = {c.model_id: c for c in sa_classes}
        sa_classes_named = defaultdict(list)
        for c in sa_classes:
            if c.model_id in sa_by_model:
                sa_classes_named[c.name].append(c)

        def sa_named(name):
            found = sa_classes_named.get(name, ())
            return found[0] if len(found) == 1 else None

        def sa_relation_loads(access, cls):
            """Link the tables of the relationships a read of ``cls``
            loads (SA_RELATION_LOAD_RULE)."""
            if cls is None or not access.rows:
                return
            found = {}

            def eager(path, at, depth):
                for relation in at.relations:
                    if relation.lazy not in SA_EAGER_LAZY or depth > 6:
                        continue
                    related = sa_named(relation.target) if relation.target else None
                    walked = (*path, relation.name)
                    if related is None or walked in found:
                        continue
                    found[walked] = (related, True)
                    eager(walked, related, depth + 1)

            eager((), cls, 0)
            for steps in access.loads:
                at, walked = cls, ()
                for owner, name, loaded in steps:
                    if owner is not None:
                        at = sa_named(owner)
                        if at is None:
                            break
                    relation = next((r for r in at.relations if r.name == name), None)
                    related = (
                        sa_named(relation.target)
                        if relation is not None and relation.target
                        else None
                    )
                    if related is None:
                        break
                    walked = (*walked, name)
                    if loaded and walked not in found:
                        found[walked] = (related, False)
                        eager(walked, related, 1)
                    at = related
            for walked, (related, is_eager) in sorted(found.items()):
                sa_counts["relation_loads"] = sa_counts.get("relation_loads", 0) + 1
                link(
                    "READS",
                    code(access.file, access.caller_id),
                    sa_by_model[related.model_id],
                    SA_RELATION_LOAD_RULE,
                    {
                        "model": access.model,
                        "line": access.model_line,
                        "column": access.model_column,
                        "relation": ".".join(walked),
                        "eager": is_eager,
                        "loaded_with": sa_by_model[cls.model_id],
                    },
                )

        for access in sa_accesses:
            if access.model.startswith(("self.", "cls.")):
                # A held model: the SQLAlchemy plugin's generic_models reads it.
                continue
            core = core_table(access)
            if core is not None:
                (target, builder), scip = core
                sa_counts["core_table_scip" if scip else "core_table"] += 1
                properties = {
                    "table_variable": access.model,
                    "line": access.model_line,
                    "column": access.model_column,
                }
                if scip:
                    tool, receipt = references.tool(access.file)
                    properties.update(indexer=tool, receipt=receipt)
                rules = (
                    (PYPIKA_SCIP_TABLE_RULE, PYPIKA_TABLE_RULE)
                    if builder == "pypika"
                    else (SA_CORE_SCIP_RULE, SA_CORE_RULE)
                )
                link(
                    "WRITES" if access.writes else "READS",
                    code(access.file, access.caller_id),
                    target,
                    rules[0] if scip else rules[1],
                    properties,
                )
                for name, sets, line, column in access.keys:
                    builder_column(
                        access.file,
                        access.caller_id,
                        target,
                        scip,
                        name,
                        sets,
                        {
                            "table_variable": access.model,
                            "line": line,
                            "column": column,
                            "key": True,
                        },
                    )
                continue
            if access.member:
                # A module member that holds no table (select(User.id)):
                # the written class is read as before, from its own access.
                continue
            if access.how == "table_method":
                sa_counts["core_not_a_table"] += 1
                continue
            if access.how == "instance":
                called = references.symbols(
                    access.file, access.method_line, access.method_column
                )
                if called is None:
                    sa_counts["instance_no_scip_index"] += 1
                    continue
                if all(c.startswith("local ") for c in called):
                    # The indexer resolved the method to nothing outside the
                    # file: the session's package was not installed for it.
                    sa_counts["instance_method_unresolved"] += 1
                    continue
                matches = [SESSION_METHOD_SYMBOL.fullmatch(c) for c in called]
                if not any(
                    m is not None and m.group(1) == access.method for m in matches
                ):
                    sa_counts["instance_not_session"] += 1
                    continue
                declared = references.value_classes(
                    access.file, access.model_line, access.model_column
                )
                if declared is None:
                    # A parameter or annotated variable: its declared type.
                    declared = annotated_classes(
                        references,
                        sa_trees,
                        access.file,
                        access.model_line,
                        access.model_column,
                    )
                if declared is None:
                    sa_counts["instance_type_unknown"] += 1
                    continue
                targets = sorted(
                    {sa_by_model[d.id] for d in declared if d.id in sa_by_model},
                    key=str,
                )
                if len(targets) != 1:
                    sa_counts["scip_not_a_mapped_class"] += 1
                    continue
                sa_counts["linked_scip"] += 1
                tool, receipt = references.tool(access.file)
                link(
                    "WRITES" if access.writes else "READS",
                    code(access.file, access.caller_id),
                    targets[0],
                    SA_SCIP_RULES["instance"],
                    {
                        "model": access.model,
                        "method": access.method,
                        "line": access.model_line,
                        "column": access.model_column,
                        "indexer": tool,
                        "receipt": receipt,
                    },
                )
                continue
            declared = references.declarations(
                access.file, access.model_line, access.model_column, access.model
            )
            if declared is not None:
                targets = sorted(
                    {sa_by_model[d.id] for d in declared if d.id in sa_by_model},
                    key=str,
                )
                if len(targets) != 1:
                    sa_counts["scip_not_a_mapped_class"] += 1
                    continue
                sa_counts["linked_scip"] += 1
                model_ids = {d.id for d in declared if d.id in sa_by_model}
                if len(model_ids) == 1:
                    model_id = model_ids.pop()
                    sa_keys(access.file, access.keys, model_id, access.how)
                    sa_relation_loads(access, sa_class_of.get(model_id))
                tool, receipt = references.tool(access.file)
                link(
                    "WRITES" if access.writes else "READS",
                    code(access.file, access.caller_id),
                    targets[0],
                    SA_SCIP_RULES[access.how],
                    {
                        "model": access.model,
                        "line": access.model_line,
                        "column": access.model_column,
                        "indexer": tool,
                        "receipt": receipt,
                    },
                )
                continue
            targets = sa_targets.get(access.model, [])
            if access.how == "get" or len(targets) != 1:
                sa_counts["not_a_mapped_class"] += 1
                continue
            sa_counts["linked"] += 1
            sa_relation_loads(access, sa_named(access.model))
            link(
                "WRITES" if access.writes else "READS",
                code(access.file, access.caller_id),
                targets[0],
                SA_NAME_RULES[access.how],
                {
                    "model": access.model,
                    "line": access.model_line,
                    "column": access.model_column,
                },
            )
        # A generic class's lookups of the model it holds, through each
        # class or call binding it.
        from deepthought.analysis.adapters.frameworks.sqlalchemy.generic_models import (
            generic_uses,
        )

        sa_generic, sa_counts["generic"] = generic_uses(
            python_trees, result, references, sa_accesses
        )
        for use in sa_generic:
            target = sa_by_model.get(use.model.id)
            if target is None:
                continue
            tool, receipt = references.tool(use.file)
            link(
                "WRITES" if use.writes else "READS",
                code(use.file, use.source_id),
                target,
                SA_GENERIC_RULE,
                {
                    "generic": use.generic,
                    "bound_by": use.how,
                    "line": use.line,
                    "column": use.column,
                    "indexer": tool,
                    "receipt": receipt,
                },
            )
        # Mapped(attribute=...) default constructors the index resolves.
        if sa_models:
            sa_names = {
                c.name for c in sa_classes if sa_by_model.get(c.model_id) in sa_models
            }

            def sa_custom_init(c, seen=()):
                return c.init or any(
                    sa_custom_init(b, seen + (c.model_id,))
                    for b in sa_bases(c)
                    if b.model_id not in seen
                )

            for file, content, tree in python_trees:
                if not references.covers(file):
                    continue
                for call in _descendants(tree.root_node, "call"):
                    function = call.child_by_field_name("function")
                    last = function
                    if function is not None and function.type == "attribute":
                        last = function.child_by_field_name("attribute")
                    if last is None or last.type != "identifier":
                        continue
                    name = last.text.decode("utf-8", "replace")
                    if name not in sa_names:
                        continue
                    declared = references.declarations(
                        file, last.start_point.row + 1, last.start_point.column, name
                    )
                    found = {
                        d.id
                        for d in declared or ()
                        if sa_by_model.get(d.id) in sa_models
                    }
                    if len(found) != 1:
                        continue
                    model_id = next(iter(found))
                    if sa_custom_init(sa_class_by_id[model_id]):
                        sa_columns_counts["constructor_custom_init"] += 1
                        continue
                    arguments = call.child_by_field_name("arguments")
                    keys = []
                    for child in arguments.named_children if arguments else ():
                        if child.type == "keyword_argument":
                            key = child.child_by_field_name("name")
                            keys.append(
                                (
                                    key.text.decode("utf-8", "replace"),
                                    True,
                                    key.start_point.row + 1,
                                    key.start_point.column,
                                )
                            )
                    sa_columns_counts["constructors"] += 1
                    sa_keys(file, keys, model_id, name)
        # SQL and JPQL text that Java code runs.
        entity_tables = {}
        for mapping in mappings:
            if mapping.member is None and mapping.entity_name:
                entity_tables.setdefault(mapping.entity_name, set()).add(
                    mapped.get(mapping.entity)
                )
        sql_counts = {
            "statements": 0,
            "not_fixed": 0,
            "unknown_entity": 0,
            # Statements by reader: sqlglot, or the token reader for SQL with
            # text the code does not fix and JPQL (tokens) or SQL sqlglot
            # rejects in every dialect (tokens_not_parsed).
            "sqlglot": 0,
            "tokens": 0,
            "tokens_not_parsed": 0,
            # Tables a Go query builder call names (go-query-builder).
            "builder": 0,
        }
        # SQL written as text anywhere (sql-text): statements that link a
        # table other rules do not link from their declaration, and those
        # that add nothing.
        text_counts = {"linked": 0, "linked_already": 0}
        typed = {(c.file, c.line, c.column) for c in facts.calls}
        row_scans = go_row_scans(facts.calls)
        go_names = [
            GoTableName(
                item.file,
                item.type_name,
                table_key(item.table.rpartition(".")[2]),
                item.line,
                item.column,
            )
            for item in facts.table_names
            if facts.requires_module(item.file, GORM_MODULES + XORM_MODULES)
        ]
        named = {(n.file, n.line) for n in go_names}
        xorm_named = {
            (n.file, n.line)
            for n in go_names
            if not facts.requires_module(n.file, GORM_MODULES)
        }
        # Document database collections the code opens by name.
        document_counts = Counter()
        store_calls = document_stores.go_calls(facts.calls)
        for file, content, tree in python_trees:
            store_calls.extend(
                document_stores.python_calls(file, tree, content, references.symbols)
            )
        for use in document_stores.collection_uses(
            store_calls,
            {
                **{f: (c, t, "go") for f, c, t in go_trees},
                **{f: (c, t, "python") for f, c, t in python_trees},
            },
            references.definition_sites,
        ):
            document_counts[f"{use.language}:{use.store}"] += 1
            link(
                "READS" if use.kind == "read" else "WRITES",
                code(
                    use.file,
                    _owner_at(result.definitions, use.file, use.line, use.column),
                ),
                table(use.file, table_key(use.collection)),
                DOCUMENT_COLLECTION_RULE,
                {
                    "collection": use.collection,
                    "store": use.store,
                    "method": use.method,
                    "line": use.line,
                    "column": use.column,
                },
            )
        built = go_builder_statements(
            facts.calls, result.definitions, facts.query_builders
        )
        go_uses = go_sql_from_facts(
            facts.calls, result.definitions, facts.text_params, built
        ) + go_query_builder_from_facts(
            facts.calls,
            result.definitions,
            facts.query_builders,
            facts.builder_tables,
        )
        for file, content, tree in go_trees:
            found = extract_go_sql(tree, content, file, result.definitions)
            go_names.extend(n for n in found[0] if (n.file, n.line) not in named)
            if file not in facts.checked or file in facts.partial:
                go_uses.extend(
                    u for u in found[1] if (u.file, u.line, u.column) not in typed
                )
        # Query tables: struct fields a loader fills with named queries.
        named_queries = defaultdict(list)
        for query in sql_queries:
            if query.name is not None:
                named_queries[query.name].append(query)
        query_fields = {}
        if named_queries:
            for file, content, tree in go_trees:
                if b"`" in content:
                    query_fields.update(
                        go_query_fields(tree, content, file, named_queries)
                    )
        if query_fields:
            for file, content, tree in go_trees:
                go_uses.extend(
                    extract_go_query_field_uses(
                        tree,
                        content,
                        file,
                        result.definitions,
                        query_fields,
                        references.definition_sites,
                    )
                )
        php_found = [
            (file, extract_php_eloquent(tree, content, file, result.definitions))
            for file, content, tree in php_trees
        ]
        # aiosql / PugSQL query objects and the named queries they load.
        python_files = {file for file, _, _ in python_trees}
        query_loaders = {}
        if any(q.name for q in sql_queries):
            from deepthought.analysis.tools.service_contracts.routes.web import (
                _python_module_file,
            )

            python_modules = {}

            def module_of(file):
                if file not in python_modules:
                    content, tree = python_sources[file]
                    python_modules[file] = python_module(file, content, tree)
                return python_modules[file]

            def imported_constant(module, name):
                origin = module.imports.get(name)
                if origin is None or "." not in origin:
                    return None
                path, _, imported = origin.rpartition(".")
                defining = _python_module_file(module.file, path, python_files)
                if defining is None:
                    return None
                where = module_of(defining)
                value = where.constants.get(imported)
                return (where, value) if value is not None else None

            python_sources = {
                file: (content, tree) for file, content, tree in python_trees
            }
            for file, content, tree in python_trees:
                if b"aiosql" not in content and b"pugsql" not in content:
                    continue
                for loader in extract_query_loaders(
                    tree, content, module_of(file), imported_constant
                ):
                    methods = loaded_queries(loader, sql_queries)
                    if methods:
                        query_loaders.setdefault(file, []).append((loader, methods))
        uses = (
            go_uses
            + [item for _, found in php_found for item in found[3]]
            + [
                item
                for file, content, tree in trees
                for item in extract_java_sql(
                    tree, content, file, result.definitions, constants
                )
            ]
            + [
                item
                for file, content, tree in python_trees
                for item in extract_python_sql(tree, content, file, result.definitions)
            ]
            + [
                item
                for file, content, tree in python_trees
                for item in extract_query_library_calls(
                    tree,
                    content,
                    file,
                    result.definitions,
                    query_loaders,
                    python_files,
                )
            ]
            + [
                item
                for file, content, tree in script_trees
                for item in extract_script_sql(
                    tree, content, file, result.definitions, references
                )
            ]
        )
        sql_paths = set(_sql_files(root, include, exclude))
        sql_names = defaultdict(list)
        for path in sql_paths:
            sql_names[path.rsplit("/", 1)[-1]].append(path)

        @functools.cache
        def sql_file(file, path):
            """(how, text) of the repository's SQL file a path written in
            ``file`` names, or None."""
            found = [
                candidate
                for candidate in (
                    posixpath.normpath(posixpath.join(posixpath.dirname(file), path)),
                    posixpath.normpath(path),
                )
                if candidate in sql_paths
            ]
            how = "sql-file"
            if not found:
                tail = posixpath.normpath(path)
                found = [
                    p
                    for p in sql_names.get(tail.rsplit("/", 1)[-1], ())
                    if p == tail or p.endswith("/" + tail)
                ]
                how = "sql-file-name"
                if len(found) != 1:
                    return None
            try:
                return how, (root / found[0]).read_text(errors="replace")
            except OSError:
                return None

        # SQL written as text anywhere, after the rules that see it run so
        # that a table they link from a declaration is not linked again.
        uses += [
            item
            for language, language_trees in (
                ("python", python_trees),
                ("script", script_trees),
                ("go", go_trees),
            )
            for file, content, tree in language_trees
            for item in extract_sql_text(
                tree, content, file, result.definitions, language, sql_file
            )
        ]
        # Tables the code makes itself (CREATE TABLE in SQL text it runs),
        # declared before its statements are linked, so their columns read.
        # A file whose schema statements a migration reader already replayed
        # (go-code: drops and renames applied) is left to that reader.
        replayed = {d.file for d in ddl}
        code_declared = set()
        for item in uses:
            for created in item.statement.created if item.statement else ():
                key = (item.file, created.name)
                if (
                    item.file in replayed
                    or key in code_declared
                    or created.name.startswith("\x00")
                ):
                    # A name the code does not fix (a configured prefix, or
                    # the whole name in a variable) declares no table.
                    continue
                code_declared.add(key)
                code_keys.extend(
                    replace(k, file=item.file, line=item.line + k.line - 1)
                    for k in item.statement.keys
                    if k.table == created.name.lower()
                )
                declare_table(
                    replace(
                        created,
                        file=item.file,
                        line=item.line + created.line - 1,
                        reader="code-sql",
                        columns=tuple(
                            (column, item.file, item.line + at - 1)
                            for column, _, at in created.columns
                        ),
                    )
                )
        for key in sorted(set(code_keys), key=lambda k: (k.file, k.line, k.table)):
            if key.references.startswith("\x00") or key.table.startswith("\x00"):
                continue  # a name the code does not fix
            foreign_key(
                key.file,
                key.line,
                key.table,
                key.references,
                key.columns,
                key.referenced_columns,
                key.on_delete,
                CODE_FOREIGN_KEY_RULE,
            )
        sql_linked = set()
        column_counts = Counter()

        def prefixed_columns(file, statement):
            """A statement naming tables after a prefix the code does not
            fix, read again by sqlglot with the prefixes dropped, when every
            table it names is one the repository has, for its columns; else
            the statement itself."""
            if not statement.prefixed_text:
                return statement
            read = statement_tables(unprefixed(statement.prefixed_text))
            if read.reader != "sqlglot" or not all(
                (scope(file), name) in tables for name in read.reads + read.writes
            ):
                return statement
            prefixed_counts["columns_read"] += 1
            return read

        def statement_column_links(file, statement, source, rule, place):
            """READS_COLUMN and WRITES_COLUMN edges of a statement whose
            tables' columns are known, resolved by sqlglot's optimizer;
            returns the tables every column reference of which resolved."""
            schema = {}
            for name in (*statement.reads, *statement.writes):
                owner = table(file, name)
                if owner in table_columns:
                    schema[name] = table_columns[owner]
            if not schema:
                return frozenset()
            found = statement_columns(statement, schema)
            if found is None:
                return frozenset()
            uses, complete = found
            column_counts["statements"] += 1
            column_counts["tables_resolved"] += len(complete)
            column_counts["tables_unresolved"] += len(set(schema) - complete)
            for use in uses:
                column_counts["uses"] += 1
                # A read says whether the statement picks rows by the
                # column (compares it with a value it is given).
                link(
                    "WRITES_COLUMN" if use.writes else "READS_COLUMN",
                    source,
                    f"{table(file, use.table)}::column::{use.column}",
                    rule,
                    dict(place) if use.writes else {**place, "filters": use.filters},
                    labels=("DbColumn", "Contract"),
                )
            return complete

        go_tree_of = {file: tree for file, _, tree in go_trees}

        def struct_field(ref):
            """(struct definition id, field name) of the Go field declared
            at a gofacts reference, or None (a variable, or a field of an
            anonymous struct)."""
            tree = go_tree_of.get(ref[1]) if ref is not None else None
            if tree is None:
                return None
            point = (ref[2] - 1, ref[3])
            node = tree.root_node.named_descendant_for_point_range(point, point)
            if node is None or node.type != "field_identifier":
                return None
            parents = [node.parent]
            while len(parents) < 4 and parents[-1] is not None:
                parents.append(parents[-1].parent)
            if None in parents or [p.type for p in parents] != [
                "field_declaration",
                "field_declaration_list",
                "struct_type",
                "type_spec",
            ]:
                return None
            holder = type_at(ref[1], ref[2])
            name = parents[3].child_by_field_name("name")
            if holder is None or name is None:
                return None
            if definitions[holder].symbol != name.text.decode("utf-8", "replace"):
                return None
            return holder, node.text.decode("utf-8", "replace")

        scan_counts = Counter()

        def scanned_fields(item):
            """MAPS_COLUMN edges from the struct whose fields a Scan of a Go
            query's rows fills to the columns the query returns there, by
            position (go_row_scans, statement_outputs)."""
            scans = row_scans.get((item.file, item.line, item.column), ())
            if not scans:
                return
            schema = {
                name: table_columns[table(item.file, name)]
                for name in item.statement.reads + item.statement.writes
                if table(item.file, name) in table_columns
            }
            outputs = statement_outputs(item.statement, schema) if schema else None
            for line, destinations in scans:
                scan_counts["scans"] += 1
                if outputs is None or len(outputs) != len(destinations):
                    scan_counts["row_unknown"] += 1
                    continue
                for output, ref in zip(outputs, destinations):
                    field = struct_field(ref)
                    if output is None or field is None:
                        continue
                    scan_counts["fields"] += 1
                    link(
                        "MAPS_COLUMN",
                        symbol(field[0]),
                        f"{table(item.file, output[0])}::column::{output[1]}",
                        GO_ROW_SCAN_RULE,
                        {
                            "line": ref[2],
                            "field": field[1],
                            "scan_file": item.file,
                            "scan_line": line,
                        },
                        labels=("DbColumn", "Contract"),
                    )

        # ent: tables and columns of the types ent generated, and the
        # builder calls and field predicates the rest of the module runs.
        ent_counts = {
            "types": 0,
            "calls": 0,
            "columns_read": 0,
            "columns": 0,
            "columns_declared": 0,
            "not_a_table_column": 0,
        }
        go_module_paths = {}
        for component in scan.components:
            if component.kind != "go_module":
                continue
            try:
                text = (root / component.manifest).read_text(errors="replace")
            except OSError:
                continue
            path = gofacts.module_path(text)
            if path:
                go_module_paths[component.manifest.rpartition("/")[0]] = path

        def go_import_path(directory):
            """The import path of a module directory's package, or None."""
            best = None
            for module_dir, path in go_module_paths.items():
                inside = (
                    module_dir == ""
                    or directory == module_dir
                    or directory.startswith(module_dir + "/")
                )
                if inside and (best is None or len(module_dir) > len(best[0])):
                    best = (module_dir, path)
            if best is None:
                return None
            rest = directory[len(best[0]) :].lstrip("/")
            return best[1] + ("/" + rest if rest else "")

        ent_types, ent_generated = {}, set()
        for file, content, tree in go_trees:
            if not ENT_GENERATED.search(content[:400]):
                continue
            ent_generated.add(file)
            found = extract_ent_type(tree, content, file)
            path = go_import_path(found.directory) if found else None
            if path:
                ent_types[path] = (found, file)
        ent_targets, ent_builders = {}, {}
        for path, (found, file) in sorted(ent_types.items()):
            ent_counts["types"] += 1
            target = table(file, found.table)
            link(
                "DECLARES",
                code(file, None),
                target,
                ENT_TABLE_RULE,
                {"line": found.line},
            )
            columns = {}
            for name, column in found.fields:
                column_node = column_for(
                    target,
                    column,
                    file,
                    ENT_COLUMN_RULE,
                    ent_counts,
                    name,
                    found.line,
                )
                if column_node is not None:
                    columns[name] = column_node
            ent_targets[path] = (target, columns)
            parent, _, own = path.rpartition("/")
            ent_builders[parent, own] = path
        owners_of_file = {}

        def owner_of(file, line, column):
            if file not in owners_of_file:
                owners_of_file[file] = list(_of_file(result.definitions, file))
            return _owner_at(owners_of_file[file], file, line, column)

        for call in facts.calls if ent_targets else ():
            if call.receiver is None or call.file in ent_generated:
                continue
            package, type_name = call.receiver
            type_name = type_name.lstrip("*")
            builder = next(
                (
                    b
                    for b in sorted(
                        (*ENT_READ_BUILDERS, *ENT_WRITE_BUILDERS), key=len, reverse=True
                    )
                    if type_name.endswith(b) and len(type_name) > len(b)
                ),
                None,
            )
            if builder is None:
                continue
            path = ent_builders.get((package, type_name[: -len(builder)].lower()))
            if path is None:
                continue
            target, columns = ent_targets[path]
            line = call.name_line or call.line
            column = call.name_column if call.name_column is not None else call.column
            source = code(call.file, owner_of(call.file, line, column))
            extra = {"line": line, "column": column, "builder": type_name}
            writes = builder in ENT_WRITE_BUILDERS
            if call.method in ENT_RUNS:
                ent_counts["calls"] += 1
                link(
                    "WRITES" if writes else "READS",
                    source,
                    target,
                    ENT_CALL_RULE,
                    extra,
                )
            elif writes and call.method.startswith(("Set", "Add", "Clear")):
                name = call.method[len("Clear") :]
                if not call.method.startswith("Clear"):
                    name = call.method[3:]
                name = name.removeprefix("Nillable")
                if name in columns:
                    ent_counts["columns_read"] += 1
                    link(
                        "WRITES_COLUMN",
                        source,
                        columns[name],
                        ENT_CALL_RULE,
                        {**extra, "field": name},
                        labels=("DbColumn", "Contract"),
                    )
        if ent_targets:
            ent_packages = {path: found for path, (found, _) in ent_types.items()}
            for file, content, tree in go_trees:
                if file in ent_generated:
                    continue
                for caller, path, name, line, column in extract_ent_predicates(
                    tree, content, file, result.definitions, ent_packages
                ):
                    column_node = ent_targets[path][1].get(name)
                    if column_node is None:
                        continue
                    ent_counts["columns_read"] += 1
                    link(
                        "READS_COLUMN",
                        code(file, caller),
                        column_node,
                        ENT_PREDICATE_RULE,
                        {"line": line, "column": column, "field": name},
                        labels=("DbColumn", "Contract"),
                    )
        # bun: tables of models embedding bun.BaseModel, and query builders
        # run on a model or a named table.
        bun_counts = {
            "models": 0,
            "calls": 0,
            "not_a_model": 0,
            "columns": 0,
            "columns_declared": 0,
            "not_a_table_column": 0,
        }
        bun_targets = {}
        for model in facts.models:
            found = bun_model(model)
            if found is None:
                continue
            name, fields = found
            bun_counts["models"] += 1
            target = table(model.file, name)
            link(
                "MAPS_TO",
                code(model.file, owner_of(model.file, model.line, model.column)),
                target,
                BUN_TABLE_RULE,
                {"model": model.type[1], "line": model.line},
            )
            for field_name, column, line in fields:
                column_for(
                    target,
                    column,
                    model.file,
                    BUN_COLUMN_RULE,
                    bun_counts,
                    field_name,
                    line,
                )
            bun_targets[model.type] = target
        for call in facts.calls:
            if call.receiver is None or call.receiver[0] != BUN_MODULE:
                continue
            writes = BUN_QUERIES.get(call.receiver[1].lstrip("*"))
            if writes is None or call.method not in ("Model", "Table"):
                continue
            targets = []
            if call.method == "Model":
                model = call.types[0] if call.types else None
                if model is not None and tuple(model) in bun_targets:
                    targets.append(bun_targets[tuple(model)])
            else:
                for texts in call.texts:
                    for text in texts or ():
                        if text and re.fullmatch(r"[A-Za-z_][\w.]*", text):
                            targets.append(table(call.file, text.rpartition(".")[2]))
            if not targets:
                bun_counts["not_a_model"] += 1
                continue
            line = call.name_line or call.line
            column = call.name_column if call.name_column is not None else call.column
            source = code(call.file, owner_of(call.file, line, column))
            for target in targets:
                bun_counts["calls"] += 1
                link(
                    "WRITES" if writes else "READS",
                    source,
                    target,
                    BUN_QUERY_RULE,
                    {"line": line, "column": column, "builder": call.receiver[1]},
                )
        go_models = {m.type: m for m in facts.models}
        named_row_calls = {
            (c.file, c.line, c.column): c
            for c in facts.calls
            if c.method in GO_NAMED_ROW_METHODS
        }

        def filled_fields(item):
            """MAPS_COLUMN edges from the struct an sqlx Get or Select fills
            (its destination's type) to the columns the statement returns,
            matched by name (go_named_fields)."""
            call = named_row_calls.get((item.file, item.line, item.column))
            if call is None:
                return
            # The destination is the struct argument nearest before the SQL
            # (sqlx.Get(store, &dest, query) passes a module type first).
            query = next(
                (i for i, t in enumerate(call.texts[:4]) if t is not None),
                len(call.types),
            )
            kind = next(
                (
                    t
                    for t, interface in reversed(
                        list(zip(call.types[:query], call.interfaces[:query]))
                    )
                    if t in go_models and not interface
                ),
                None,
            )
            fields = go_named_fields(go_models, kind) if kind else {}
            row = row_of(item) if fields else None
            for name, column_at in row or ():
                found = fields.get(name) or fields.get(name.lower())
                if column_at is None or found is None:
                    continue
                model, field = found
                holder = next(
                    (
                        d.id
                        for d in result.definitions
                        if d.file == model.file
                        and d.line == model.line
                        and "." not in d.symbol
                    ),
                    None,
                )
                if holder is None:
                    continue
                scan_counts["named_fields"] += 1
                link(
                    "MAPS_COLUMN",
                    symbol(holder),
                    f"{table(item.file, column_at[0])}::column::{column_at[1]}",
                    GO_NAMED_ROW_RULE,
                    {
                        "line": field.line,
                        "field": field.name,
                        "scan_file": item.file,
                        "scan_line": item.line,
                    },
                    labels=("DbColumn", "Contract"),
                )

        script_tree_of = {file: tree for file, _, tree in script_trees}
        row_types = {}

        def row_of(item):
            """The row ``item``'s statement returns (statement_row), counted."""
            schema = {
                name: table_columns[table(item.file, name)]
                for name in item.statement.reads + item.statement.writes
                if table(item.file, name) in table_columns
            }
            row = statement_row(item.statement, schema) if schema else None
            scan_counts["named_calls"] += 1
            if row is None:
                scan_counts["named_row_unknown"] += 1
            return row

        def named_fields(item, row, site, fields, rule):
            """MAPS_COLUMN edges from the type declared at ``site`` (file,
            line) to the columns ``row`` passes on, for each of its
            ``fields`` (name, line) named as an output."""
            holder = next(
                (
                    d.id
                    for d in result.definitions
                    if d.file == site[0] and d.line == site[1] and "." not in d.symbol
                ),
                None,
            )
            if not fields or holder is None:
                return
            by_name = dict(fields)
            for name, column_at in row:
                if column_at is None or name not in by_name:
                    continue
                scan_counts["named_fields"] += 1
                link(
                    "MAPS_COLUMN",
                    symbol(holder),
                    f"{table(item.file, column_at[0])}::column::{column_at[1]}",
                    rule,
                    {
                        "line": by_name[name],
                        "field": name,
                        "scan_file": item.file,
                        "scan_line": item.line,
                    },
                    labels=("DbColumn", "Contract"),
                )

        def typed_rows(item):
            """MAPS_COLUMN edges from the type a JavaScript or TypeScript
            driver call types its rows with (script_row_types, resolved by
            a SCIP index) to the columns the statement returns, by name: a
            driver gives each row a property per output, named as the
            database names it (statement_row)."""
            tree = script_tree_of.get(item.file)
            if tree is None:
                return
            if item.file not in row_types:
                row_types[item.file] = script_row_types(tree)
            named = row_types[item.file].get((item.line, item.column))
            row = row_of(item) if named else None
            if row is None:
                return
            for line, column in named:
                for site_file, site_line, site_column in (
                    references.definition_sites(item.file, line, column) or ()
                ):
                    site_tree = script_tree_of.get(site_file)
                    fields = (
                        script_type_fields(site_tree, site_line, site_column)
                        if site_tree is not None
                        else None
                    )
                    named_fields(
                        item, row, (site_file, site_line), fields, SCRIPT_ROW_TYPE_RULE
                    )

        python_tree_of = {file: tree for file, _, tree in python_trees}
        row_classes = {}

        def classed_rows(item):
            """MAPS_COLUMN edges from the class a psycopg cursor builds its
            rows with (class_row, python_row_classes) to the columns the
            statement run on it returns, by name: class_row calls the class
            with each output as a keyword argument."""
            tree = python_tree_of.get(item.file)
            if tree is None:
                return
            if item.file not in row_classes:
                row_classes[item.file] = python_row_classes(tree)
            made = row_classes[item.file].get((item.line, item.column))
            if made is None:
                return
            factory, named = made
            if not any(
                PSYCOPG_CLASS_ROW_SYMBOL.fullmatch(s)
                for s in references.symbols(item.file, *factory) or ()
            ):
                return
            row = row_of(item)
            if row is None:
                return
            for site_file, site_line, site_column in (
                references.definition_sites(item.file, *named) or ()
            ):
                site_tree = python_tree_of.get(site_file)
                fields = (
                    python_class_fields(site_tree, site_line, site_column)
                    if site_tree is not None
                    else None
                )
                named_fields(
                    item, row, (site_file, site_line), fields, PYTHON_ROW_CLASS_RULE
                )

        # The columns of a query builder's statement whose text no SQL call
        # was seen running (a module's own wrapper runs it): at the builder.
        run = {
            (u.file, u.statement.text or u.statement.prefixed_text)
            for u in go_uses
            if u.statement is not None
        }
        for item in built:
            if (item.file, item.statement.text) not in run:
                statement_column_links(
                    item.file,
                    prefixed_columns(item.file, item.statement),
                    code(item.file, item.owner_id),
                    SQL_RULES["go-query-builder"],
                    {"line": item.line, "column": item.column},
                )

        for item in uses:
            if item.how in _TEXT_HOWS:
                source = code(item.file, item.owner_id)
                if all(
                    (kind, source[1], table(item.file, name)) in sql_linked
                    for kind, names in (
                        ("READS", item.statement.reads),
                        ("WRITES", item.statement.writes),
                    )
                    for name in names
                ) and all(
                    ("READS", source[1], catalog(name)) in sql_linked
                    for name in item.statement.catalogs
                ):
                    text_counts["linked_already"] += 1
                    continue
                text_counts["linked"] += 1
            else:
                sql_counts["statements"] += 1
            if item.statement is None:
                sql_counts["not_fixed"] += 1
                continue
            if item.how not in _TEXT_HOWS:
                sql_counts[item.statement.reader] += 1
            source = code(item.file, item.owner_id)
            place = {"line": item.line, "column": item.column}
            complete = (
                ()
                if item.jpql
                else statement_column_links(
                    item.file,
                    prefixed_columns(item.file, item.statement),
                    source,
                    SQL_RULES[item.how],
                    place,
                )
            )
            if item.how == "go-sql-types":
                scanned_fields(item)
                filled_fields(item)
            elif item.how in ("script-sql", "typeorm-sql"):
                typed_rows(item)
            elif item.how == "python-sql":
                classed_rows(item)
            for kind, names in (
                ("READS", item.statement.reads),
                ("WRITES", item.statement.writes),
            ):
                for name in names:
                    if item.jpql:
                        targets = entity_tables.get(name, set())
                        if len(targets) != 1 or None in targets:
                            sql_counts["unknown_entity"] += 1
                            continue
                        target, extra = next(iter(targets)), {"entity": name}
                    else:
                        target, extra = table(item.file, name), {}
                        if name in complete:
                            extra["columns_resolved"] = True
                    if (
                        item.how in _TEXT_HOWS
                        and (kind, source[1], target) in sql_linked
                    ):
                        continue
                    if item.how not in _TEXT_HOWS:
                        # Only other rules' links stand for a text: two
                        # statements of one declaration each keep theirs.
                        sql_linked.add((kind, source[1], target))
                    link(kind, source, target, SQL_RULES[item.how], {**extra, **place})
            for name in () if item.jpql else item.statement.catalogs:
                # Reads of database system catalogs (Statement.catalogs).
                if (
                    item.how in _TEXT_HOWS
                    and ("READS", source[1], catalog(name)) in sql_linked
                ):
                    continue
                if item.how not in _TEXT_HOWS:
                    sql_linked.add(("READS", source[1], catalog(name)))
                sql_counts["catalog_reads"] = sql_counts.get("catalog_reads", 0) + 1
                link("READS", source, catalog(name), SQL_RULES[item.how], place)
        # MyBatis mapper XML: the namespace names the mapper interface.
        mapper_methods = {}
        for d in result.definitions:
            if d.file.endswith(".java") and "." in d.symbol:
                owner, _, method = d.symbol.rpartition(".")
                mapper_methods.setdefault((owner, method), []).append(d)
        mybatis_counts = {"statements": 0, "not_fixed": 0, "method_found": 0}
        for item in mapper_statements:
            mybatis_counts["statements"] += 1
            owner = item.namespace.rpartition(".")[2]
            suffix = item.namespace.replace(".", "/")
            methods = [
                d
                for d in mapper_methods.get((owner, item.id), ())
                if d.file[: -len(".java")] == suffix
                or d.file[: -len(".java")].endswith("/" + suffix)
            ]
            if len(methods) == 1:
                mybatis_counts["method_found"] += 1
                source = symbol(methods[0].id)
            else:
                source = (["File"], f"{repo_url}::{item.file}::file")
            if item.statement is None:
                mybatis_counts["not_fixed"] += 1
                continue
            for kind, names in (
                ("READS", item.statement.reads),
                ("WRITES", item.statement.writes),
            ):
                for name in names:
                    link(
                        kind,
                        source,
                        table(item.file, name),
                        SQL_RULES["mybatis-mapper-xml"],
                        {"statement": f"{item.namespace}.{item.id}", "line": item.line},
                    )
            for name in item.statement.catalogs:
                link(
                    "READS",
                    source,
                    catalog(name),
                    SQL_RULES["mybatis-mapper-xml"],
                    {"statement": f"{item.namespace}.{item.id}", "line": item.line},
                )
        # Queries of SQL files: the file reads and writes their tables, once
        # per query name and table (a seed or dump file inserts into one
        # table many times: the first statement's line stands for them).
        queried = set()
        for query in sql_queries:
            for kind, names in (
                ("READS", query.statement.reads),
                ("WRITES", query.statement.writes),
            ):
                for name in names:
                    if (query.file, query.name, kind, name) in queried:
                        continue
                    queried.add((query.file, query.name, kind, name))
                    link(
                        kind,
                        (["File"], f"{repo_url}::{query.file}::file"),
                        table(query.file, name),
                        SQL_RULES["sql-file-query"],
                        {"statement": query.name, "line": query.line}
                        if query.name is not None
                        else {"line": query.line},
                    )
            for name in query.statement.catalogs:
                if (query.file, query.name, "catalog", name) in queried:
                    continue
                queried.add((query.file, query.name, "catalog", name))
                link(
                    "READS",
                    (["File"], f"{repo_url}::{query.file}::file"),
                    catalog(name),
                    SQL_RULES["sql-file-query"],
                    {"statement": query.name, "line": query.line}
                    if query.name is not None
                    else {"line": query.line},
                )
        entity_counts = {"linked": 0, "not_an_entity": 0}
        for file, content, tree in trees:
            for use in extract_entity_manager(tree, content, file, result.definitions):
                entity = next(
                    (
                        c
                        for c in use.candidates
                        if len(entities.get(c, ())) == 1 and c in mapped
                    ),
                    None,
                )
                if entity is None:
                    entity_counts["not_an_entity"] += 1
                    continue
                entity_counts["linked"] += 1
                link(
                    "WRITES" if use.writes else "READS",
                    code(use.file, use.owner_id),
                    mapped[entity],
                    SQL_RULES["jpa-entity-manager"],
                    {"entity": entity, "line": use.line, "column": use.column},
                )
        # GORM models: TableName methods, default names and the calls.
        gorm_models, gorm_uses, gorm_naming = [], [], False
        checked_calls = {
            (c.file, c.name_line, c.name_column): c
            for c in facts.calls
            if c.name_line is not None and c.receiver == ("gorm.io/gorm", "DB")
        }
        for file, content, tree in go_trees:
            found = extract_gorm(tree, content, file, result.definitions, checked_calls)
            gorm_models.extend(found[0])
            gorm_uses.extend(found[1])
            gorm_naming = gorm_naming or found[2]
        go_types = {}
        for d in result.definitions:
            if d.file.endswith(".go"):
                key = (d.file.rpartition("/")[0], d.symbol)
                go_types.setdefault(key, []).append(d)

        def owner(file, type_name):
            """The one declaration of the type in the file's package."""
            found = go_types.get((file.rpartition("/")[0], type_name), [])
            return found[0] if len(found) == 1 else None

        gorm_counts = {"linked": 0, "type_not_found": 0}
        gorm_targets, xorm_targets = {}, {}
        for item in go_names:
            declared = owner(item.file, item.type_name)
            if declared is None:
                gorm_counts["type_not_found"] += 1
                continue
            gorm_counts["linked"] += 1
            target = table(item.file, item.table)
            # xorm's models are not GORM's: GORM's call patterns, which do
            # not check the receiver, leave them out.
            (xorm_targets if (item.file, item.line) in xorm_named else gorm_targets)[
                (item.file.rpartition("/")[0], item.type_name)
            ] = target
            link(
                "MAPS_TO",
                symbol(declared.id),
                target,
                XORM_TABLE_RULE
                if (item.file, item.line) in xorm_named
                else GORM_TABLE_TYPES_RULE
                if (item.file, item.line) in named
                else GORM_TABLE_RULE,
                {"line": item.line, "column": item.column},
            )
        modules = sorted(
            (
                (c.name, c.manifest.rpartition("/")[0])
                for c in scan.components
                if c.kind == "go_module" and c.name
            ),
            key=lambda m: -len(m[0]),
        )

        def package_directory(import_path):
            for module, directory in modules:
                if import_path == module or import_path.startswith(module + "/"):
                    rest = import_path[len(module) :].strip("/")
                    return "/".join(p for p in (directory, rest) if p)
            return None

        # A configured NamingStrategy changes every default name.
        gorm_defaults, pending = 0, {}
        for model in sorted(
            [] if gorm_naming else gorm_models,
            key=lambda m: (m.file, m.line, m.column),
        ):
            directory = (
                model.file.rpartition("/")[0]
                if model.package is None
                else package_directory(model.package)
            )
            if directory is None:
                continue
            key = (directory, model.type_name)
            if key in gorm_targets or key in pending:
                continue
            found = go_types.get(key, [])
            declared = found[0] if len(found) == 1 else None
            if declared is not None:
                pending[key] = (declared, model.type_name)
        # GORM's own NamingStrategy at the version each module selects.
        by_module = {}
        for key, (declared, type_name) in pending.items():
            module = facts.module_of(declared.file)
            by_module.setdefault(module, []).append((key, declared, type_name))
        gorm_naming_unread = {}
        for module, models in sorted(by_module.items(), key=lambda m: m[0] or ""):
            if module is None:
                gorm_naming_unread["."] = (
                    f"{len(models)} models outside every Go module"
                )
                continue
            names, reason = gorm_table_names(
                root, module, [type_name for _, _, type_name in models]
            )
            if reason is not None and reason.startswith(GORM_NOT_SELECTED):
                gorm_counts["module_without_gorm"] = gorm_counts.get(
                    "module_without_gorm", 0
                ) + len(models)
                continue
            if reason is not None:
                gorm_naming_unread[module or "."] = reason
                continue
            for key, declared, type_name in models:
                gorm_defaults += 1
                target = table(declared.file, table_key(names[type_name]))
                gorm_targets[key] = target
                link(
                    "MAPS_TO",
                    symbol(declared.id),
                    target,
                    GORM_DEFAULT_RULE,
                    {"line": declared.line, "column": declared.column},
                )
        # sqlc's generated models: each struct of a package's models file
        # stands for the table of the package's schema with its columns.
        sqlc_packages = [
            package
            for path, text in find_sqlc_configs(root, kept_directories, _is_test_source)
            for package in read_sqlc_config(path, text)
        ]
        sqlc_counts = {"configs": len(sqlc_packages)}
        if sqlc_packages:
            models_files = {p.models_file for p in sqlc_packages}
            structs = {
                file: sqlc_model_structs(tree, content, file)
                for file, content, tree in go_trees
                if file in models_files
            }
            sqlc_links, found = match_sqlc_models(
                sqlc_packages, structs, [d for d in ddl if d.columns_read]
            )
            sqlc_counts.update(found)
            for struct, item in sqlc_links:
                found = go_types.get((struct.file.rpartition("/")[0], struct.name), [])
                declared = next((d for d in found if d.file == struct.file), None)
                if declared is None:
                    sqlc_counts["type_not_found"] = (
                        sqlc_counts.get("type_not_found", 0) + 1
                    )
                    continue
                link(
                    "MAPS_TO",
                    symbol(declared.id),
                    table(item.file, item.name),
                    SQLC_MODEL_RULE,
                    {"line": struct.line, "column": struct.column},
                )
        gorm_access = {"linked": 0, "not_a_model": 0}
        # Each call chain's model tables, by where the chain starts (every
        # call of a chain starts there), and the chains that write.
        gorm_chains, gorm_chain_writes = defaultdict(set), set()

        def gorm_target(file, model):
            directory = (
                file.rpartition("/")[0]
                if model.package is None
                else package_directory(model.package)
            )
            return gorm_targets.get((directory, model.name))

        # A chain's FROM clause, from its Table and Joins calls, with the
        # tables of the models it names: (clause, {table key: target}).
        gorm_froms = {}
        for use in gorm_uses:
            if use.tables is None:
                continue
            clause, named = use.tables, {}
            for i, model in enumerate(use.table_models):
                target = gorm_target(use.file, model)
                if target is None:
                    break
                key = target.rsplit("::", 1)[1]
                clause = clause.replace(f"\x00{i}\x00", key)
                named[key] = target
            else:
                clause = _from_tables(clause)
                if clause is not None:
                    gorm_froms[(use.file, use.line, use.column)] = (clause, named)
        # Lookups on a type parameter: (directory, declaration) -> {(index,
        # reads, writes)}.
        gorm_generic = defaultdict(set)
        # Lookups on a parameter: (file, line, column) -> {(reads, writes)}.
        gorm_parameters = defaultdict(set)
        for use in gorm_uses:
            target = gorm_target(use.file, use.model)
            if target is None and use.generic is None and use.parameter is not None:
                gorm_access["parameter"] = gorm_access.get("parameter", 0) + 1
                line, column, named_at, index = use.parameter
                gorm_parameters[("at", use.file, line, column)].add(
                    (use.reads, use.writes)
                )
                if named_at is not None:
                    gorm_parameters[("of", use.file, named_at, index)].add(
                        (use.reads, use.writes)
                    )
                continue
            if target is None and use.generic is not None:
                gorm_access["generic"] = gorm_access.get("generic", 0) + 1
                gorm_generic[(use.file.rpartition("/")[0], use.generic[0])].add(
                    (use.generic[1], use.reads, use.writes)
                )
                continue
            if target is None:
                gorm_access["not_a_model"] += 1
                continue
            gorm_access["linked"] += 1
            gorm_chains[(use.file, use.line, use.column)].add(target)
            if use.writes:
                gorm_chain_writes.add((use.file, use.line, use.column))
            source = code(use.file, use.caller_id)
            for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                if used:
                    link(
                        kind,
                        source,
                        target,
                        GORM_CALL_RULE,
                        {
                            "model": use.model.name,
                            "line": use.line,
                            "column": use.column,
                        },
                    )
        # xorm: a method xorm declares, passed a model.
        xorm_access = {"linked": 0, "not_a_model": 0}
        for call in facts.calls:
            if re.sub(r"/v\d+$", "", call.declared) not in XORM_MODULES:
                continue
            reads, writes = call.method in XORM_READS, call.method in XORM_WRITES
            if not (reads or writes):
                continue
            targets = []
            for kind in call.types[:3]:
                directory = package_directory(kind[0]) if kind else None
                target = xorm_targets.get((directory, kind[1])) if directory else None
                if target is not None and target not in dict(targets):
                    targets.append((target, kind[1]))
            if not targets:
                xorm_access["not_a_model"] += 1
                continue
            xorm_access["linked"] += 1
            source = code(
                call.file,
                _owner_at(result.definitions, call.file, call.line, call.column),
            )
            for target, model in targets:
                link(
                    "READS" if reads else "WRITES",
                    source,
                    target,
                    XORM_CALL_RULE,
                    {
                        "model": model,
                        "method": call.method,
                        "line": call.line,
                        "column": call.column,
                    },
                )
        # beego's ORM: the models its methods are given, their tables and
        # columns, and the columns a query's expressions name.
        beego_counts = {
            "models": 0,
            "calls": 0,
            "columns_read": 0,
            "not_a_model": 0,
            "columns": 0,
            "columns_declared": 0,
            "not_a_table_column": 0,
        }
        beego_calls = [
            c
            for c in facts.calls
            if re.sub(r"/v\d+(?=/|$)", "", c.declared)
            in {re.sub(r"/v\d+(?=/|$)", "", m) for m in BEEGO_ORM_MODULES}
        ]
        beego_affixes, beego_registered = {}, set()
        if beego_calls:
            constants = {(f, ln, col): v for f, ln, col, v in facts.constant_values}
            for file, content, tree in go_trees:
                for prefix, suffix, line, column, models in extract_beego_registrations(
                    tree, content, file
                ):
                    if prefix is None or suffix is None:
                        # A prefix the code does not fix (configuration)
                        # leaves the table its own name.
                        value = constants.get((file, line, column), "")
                        prefix, suffix = (value, "") if prefix is None else ("", value)
                    for package, name in models:
                        directory = (
                            file.rpartition("/")[0]
                            if package is None
                            else package_directory(package)
                        )
                        if directory is not None:
                            beego_affixes[directory, name] = (prefix, suffix)
                            beego_registered.add((directory, name))
        beego_named = {
            (item.file.rpartition("/")[0], item.type_name): item.table
            for item in facts.table_names
        }
        beego_defaults = not any(
            b"SetNameStrategy(" in content for _, content, _ in go_trees
        )
        go_model_types = {m.type: m for m in facts.models}
        beego_targets, beego_names = {}, {}

        def beego_model(kind):
            """(table target, {column: node}) of a model type, or None."""
            if kind is None:
                return None
            kind = tuple(kind)
            if kind in beego_targets:
                return beego_targets[kind]
            model = go_model_types.get(kind)
            directory = package_directory(kind[0])
            if model is None or directory is None:
                beego_targets[kind] = None
                return None
            prefix, suffix = beego_affixes.get((directory, kind[1]), ("", ""))
            name = beego_named.get((directory, kind[1])) or beego_snake(kind[1])
            name = table_key(prefix + name + suffix)
            target = table(model.file, name)
            beego_names[target] = name
            beego_counts["models"] += 1
            link(
                "MAPS_TO",
                code(model.file, owner_of(model.file, model.line, model.column)),
                target,
                BEEGO_TABLE_RULE,
                {"model": kind[1], "line": model.line},
            )
            columns = {}
            for field_name, column, line in beego_columns(model, beego_defaults):
                node = column_for(
                    target,
                    column,
                    model.file,
                    BEEGO_COLUMN_RULE,
                    beego_counts,
                    field_name,
                    line,
                )
                if node is not None:
                    columns[column] = node
            beego_targets[kind] = (target, columns)
            return beego_targets[kind]

        def beego_link(call, kind, target, columns=None, extra=None):
            line = call.name_line or call.line
            column = call.name_column if call.name_column is not None else call.column
            source = code(call.file, owner_of(call.file, line, column))
            properties = {"line": line, "column": column, "method": call.method}
            if columns is None:
                beego_counts["calls"] += 1
                link(kind, source, target, BEEGO_QUERY_RULE, properties)
                return
            for name in extra:
                node = columns.get(name)
                if node is None:
                    continue
                beego_counts["columns_read"] += 1
                link(
                    kind,
                    source,
                    node,
                    BEEGO_QUERY_RULE,
                    {**properties, "field": name},
                    labels=("DbColumn", "Contract"),
                )

        def texts_of(call, start):
            return [
                text for texts in call.texts[start:] for text in texts or () if text
            ]

        # Tables by name, for QueryTable given a name: a name after a prefix
        # the code does not fix is the model's table of that name.
        beego_tables = {}
        for model in facts.models:
            if (model.file.rpartition("/")[0], model.type[1]) in beego_registered:
                found = beego_model(model.type)
                if found is not None:
                    beego_tables.setdefault(beego_names[found[0]], found)
        for call in beego_calls:
            if call.method in BEEGO_MODEL_CALLS and call.types:
                found = beego_model(call.types[0])
                if found is not None:
                    beego_tables.setdefault(beego_names[found[0]], found)
        beego_chains = defaultdict(list)
        held = (
            go_held_values(facts.calls, facts.returns, facts.held_calls)
            if beego_calls
            else None
        )
        for call in beego_calls:
            receiver = call.receiver[1].lstrip("*") if call.receiver else ""
            if receiver not in ("Ormer", "TxOrmer", "DQL", "DML", "QueryM2Mer"):
                continue
            access = BEEGO_MODEL_CALLS.get(call.method)
            if access is None:
                continue
            found = beego_model(call.types[0] if call.types else None)
            if found is None and call.method == "QueryTable":
                names = texts_of(call, 0)[:1]
                match = names and re.fullmatch(r"(\x00?)([A-Za-z_]\w*)", names[0])
                if match:
                    name = table_key(beego_snake(match.group(2)))
                    found = beego_tables.get(name) or (
                        table(call.file, match.group(1) + name),
                        {},
                    )
            if found is None:
                beego_counts["not_a_model"] += 1
                continue
            target, columns = found
            reads, writes = access
            if call.method == "QueryTable" and call.reference is not None:
                beego_chains[held(call.reference)].append(found)
            for kind, on in (("READS", reads), ("WRITES", writes)):
                if on:
                    beego_link(call, kind, target)
            if call.method in ("Read", "ReadForUpdate", "Update"):
                beego_link(
                    call,
                    "WRITES_COLUMN" if call.method == "Update" else "READS_COLUMN",
                    target,
                    columns,
                    texts_of(call, 1),
                )
        def beego_query_seter(call, target, columns):
            if call.method in BEEGO_SET_WRITES:
                beego_link(call, "WRITES", target)
            elif call.method in BEEGO_COLUMN_READS:
                names = [beego_column_expression(t) for t in texts_of(call, 0)]
                if call.method == "Filter" or call.method == "Exclude":
                    names = names[:1]
                beego_link(
                    call, "READS_COLUMN", target, columns, [n for n in names if n]
                )

        # A QuerySeter's calls act on the tables of the QueryTable calls whose
        # value reaches it, through a chain, a variable or a helper's return.
        for call in beego_calls:
            receiver = call.receiver[1].lstrip("*") if call.receiver else ""
            if receiver != "QuerySeter" or call.operand is None:
                continue
            reached = {}
            for target, columns in beego_chains.get(held(call.operand), ()):
                reached.setdefault(target, columns)
            for target, columns in reached.items():
                beego_query_seter(call, target, columns)
        # Bind each generic lookup's parameter where the declaration is
        # instantiated, following parameters passed on to other generics.
        if gorm_generic:
            instantiated = defaultdict(list)
            for item in facts.instances:
                directory = package_directory(item.generic[0])
                if directory is not None:
                    instantiated[(directory, item.generic[1])].append(item)

            def gorm_bound(key, index, seen):
                for item in instantiated.get(key, ()):
                    if index >= len(item.arguments):
                        continue
                    argument = item.arguments[index]
                    if argument[0] == "type":
                        if argument[1] is not None:
                            yield item, GoType(*argument[1])
                        continue
                    owner = (item.file.rpartition("/")[0], item.owner)
                    if item.owner and owner != key and (owner, argument[2]) not in seen:
                        seen.add((owner, argument[2]))
                        yield from gorm_bound(owner, argument[2], seen)

            for key, wanted in sorted(gorm_generic.items()):
                for index, reads, writes in sorted(wanted):
                    for item, model in gorm_bound(key, index, {(key, index)}):
                        target = gorm_target(item.file, model)
                        if target is None:
                            continue
                        gorm_access["generic_bindings"] = (
                            gorm_access.get("generic_bindings", 0) + 1
                        )
                        source = code(
                            item.file,
                            _owner_at(
                                result.definitions, item.file, item.line, item.column
                            ),
                        )
                        for kind, used in (("READS", reads), ("WRITES", writes)):
                            if used:
                                link(
                                    kind,
                                    source,
                                    target,
                                    GORM_GENERIC_RULE,
                                    {
                                        "model": model.name,
                                        "generic": key[1],
                                        "line": item.line,
                                        "column": item.column,
                                    },
                                )
        # Bind each lookup on a parameter at the calls that give it a model.
        # A call through an interface method gives the parameter to each
        # method the type checker says the call may run.
        gorm_dispatch = defaultdict(set)
        for item in facts.implementations if gorm_parameters else ():
            for interface_method, method in item.dispatches:
                gorm_dispatch[interface_method[:2]].add(method[:2])
        for file, line, column, callee, typed in (
            facts.interface_passes if gorm_parameters else ()
        ):
            for _, parameter, named, index in typed:
                if parameter is None or named is None:
                    continue
                wanted = set(gorm_parameters.get(("at", *parameter[1:]), ()))
                for method in gorm_dispatch.get(callee[1:3], ()) if callee else ():
                    wanted |= gorm_parameters.get(("of", *method, index), set())
                if not wanted:
                    continue
                target = gorm_target(file, GoType(*named))
                if target is None:
                    continue
                gorm_access["parameter_bindings"] = (
                    gorm_access.get("parameter_bindings", 0) + 1
                )
                source = code(file, _owner_at(result.definitions, file, line, column))
                for reads, writes in sorted(wanted):
                    for kind, used in (("READS", reads), ("WRITES", writes)):
                        if used:
                            link(
                                kind,
                                source,
                                target,
                                GORM_PARAMETER_RULE,
                                {
                                    "model": named[1],
                                    "line": line,
                                    "column": column,
                                },
                            )
        # GORM columns: the fields of each model struct as GORM's schema
        # parser takes them, named by GORM's own tag parsing and naming.
        gorm_columns_counts = Counter()
        go_structs = {s.type: s for s in facts.models}
        gorm_model_structs = {}
        for s_ in facts.models:
            key = (s_.file.rpartition("/")[0], s_.type[1])
            if key in gorm_targets:
                gorm_model_structs[key] = s_

        def gorm_reachable(struct, seen):
            """The structs whose fields a model may take: itself and the
            structs its fields embed, through the type checker's types."""
            found = [struct]
            for f in struct.fields:
                if f.type in go_structs and f.type not in seen and f.kind == "struct":
                    seen.add(f.type)
                    found += gorm_reachable(go_structs[f.type], seen)
            return found

        gorm_by_module = defaultdict(list)
        for key, struct in sorted(gorm_model_structs.items()):
            gorm_by_module[facts.module_of(struct.file)].append((key, struct))
        gorm_field_at, gorm_field_name = defaultdict(dict), {}
        gorm_table_columns = defaultdict(dict)  # table -> {column: DbColumn}
        gorm_attrs = {}  # model key -> {Go field name: DbColumn}
        GORM_MODEL = ("gorm.io/gorm", "Model")
        GORM_MODEL_FIELDS = ("ID", "CreatedAt", "UpdatedAt", "DeletedAt")
        if gorm_model_structs and any(
            gorm_column_naming(tree, content) for _, content, tree in go_trees
        ):
            # A configured NamingStrategy may rename every default column.
            gorm_columns_counts["naming_strategy_configured"] = len(gorm_model_structs)
            gorm_by_module = {}
        for module, models in sorted(gorm_by_module.items(), key=lambda m: m[0] or ""):
            if module is None:
                continue
            structs, seen = [], set()
            for _, struct in models:
                seen.add(struct.type)
                structs += gorm_reachable(struct, seen)
            requests = list(
                dict.fromkeys(
                    [(f.tag, f.name) for st in structs for f in st.fields]
                    + [("", name) for name in GORM_MODEL_FIELDS]
                )
            )
            found, reason = gorm_lookup(root, module, fields=requests)
            if reason is not None and reason.startswith(GORM_NOT_SELECTED):
                # A type with a TableName method in a module without GORM
                # (another library's model): GORM names none of its columns.
                gorm_columns_counts["module_without_gorm"] += len(models)
                continue
            if reason is not None:
                gorm_naming_unread[module or "."] = reason
                gorm_columns_counts["naming_unread"] += len(models)
                continue
            settings = dict(zip(requests, found.get("fields", [])))

            def gorm_flatten(struct, prefix, seen):
                columns = []
                for f in struct.fields:
                    tag = settings[(f.tag, f.name)]
                    if not f.name[:1].isupper() or tag.get("ignored"):
                        continue
                    if (
                        (f.embedded or tag.get("embedded"))
                        and f.kind == "struct"
                        and not tag.get("typed")
                    ):
                        inner = prefix + tag.get("prefix", "")
                        if f.type == GORM_MODEL:
                            for name in GORM_MODEL_FIELDS:
                                columns.append(
                                    (None, name, inner + settings[("", name)]["column"])
                                )
                        elif f.type in go_structs and f.type not in seen:
                            columns += gorm_flatten(
                                go_structs[f.type], inner, seen | {f.type}
                            )
                        else:
                            gorm_columns_counts["embedded_unread"] += 1
                        continue
                    if f.kind == "value" or tag.get("typed"):
                        columns.append(((struct, f), f.name, prefix + tag["column"]))
                return columns

            for key, struct in models:
                target = gorm_targets[key]
                attrs = gorm_attrs.setdefault(key, {})
                for where, name, column in gorm_flatten(struct, "", {struct.type}):
                    owner_struct, f = where if where is not None else (struct, None)
                    column_target = column_for(
                        target,
                        column,
                        owner_struct.file,
                        GORM_COLUMN_RULE,
                        gorm_columns_counts,
                        name,
                        f.line if f is not None else None,
                    )
                    if column_target is None:
                        continue
                    if owner_struct is struct:
                        attrs[name] = column_target
                    else:
                        # A promoted field: the struct's own field of the
                        # same name shadows it (Go's selector rule).
                        attrs.setdefault(name, column_target)
                    gorm_table_columns[target][
                        column_target.rsplit("::column::", 1)[1]
                    ] = column_target
                    if f is not None:
                        site = (owner_struct.file, f.line, f.column)
                        gorm_field_at[site][target] = column_target
                        gorm_field_name[site] = name
        gorm_foreign_keys(
            gorm_model_structs, go_structs, gorm_targets, gorm_attrs, link
        )

        def gorm_associations(key):
            """{field name: model key} of a model's associations."""
            found = {}
            for f in getattr(gorm_model_structs.get(key), "fields", ()):
                if f.embedded or f.kind not in ("struct", "many") or not f.type:
                    continue
                related = go_structs.get(tuple(f.type))
                if related is None:
                    continue
                related_key = (related.file.rpartition("/")[0], f.type[1])
                if related_key in gorm_targets:
                    found[f.name] = related_key
            return found

        # Associations a reading chain's Preload calls load.
        for use in gorm_uses:
            if not use.reads or not use.preloads:
                continue
            target = gorm_target(use.file, use.model)
            if target is None:
                continue
            directory = (
                use.file.rpartition("/")[0]
                if use.model.package is None
                else package_directory(use.model.package)
            )
            owner_key = (directory, use.model.name)
            for path, _, _ in use.preloads:
                if path == ("*",):
                    walks = [
                        ((name,), related)
                        for name, related in sorted(
                            gorm_associations(owner_key).items()
                        )
                    ]
                else:
                    walks, key = [], owner_key
                    for index, step in enumerate(path):
                        key = gorm_associations(key).get(step)
                        if key is None:
                            break
                        walks.append((path[: index + 1], key))
                for walked, related in walks:
                    gorm_access["preloads"] = gorm_access.get("preloads", 0) + 1
                    link(
                        "READS",
                        code(use.file, use.caller_id),
                        gorm_targets[related],
                        GORM_PRELOAD_RULE,
                        {
                            "model": use.model.name,
                            "line": use.line,
                            "column": use.column,
                            "relation": ".".join(walked),
                            "loaded_with": target,
                        },
                    )
        go_tree_map = {file: (content, tree) for file, content, tree in go_trees}
        # Methods whose struct-literal arguments are conditions: all of
        # them, or those after the destination (index 0).
        GORM_CONDITIONS = {"Where", "Not", "Or", "Having"}
        GORM_INLINE_CONDITIONS = {
            "First",
            "Last",
            "Take",
            "Find",
            "Delete",
            "FirstOrInit",
        }

        def go_direction(node, counts):
            """The column edges of a Go field reference at ``node``: None in
            a file the analysis does not read (tests)."""
            if node is None:
                return None
            parent = node.parent
            if parent is not None and parent.type == "selector_expression":
                holder = parent.parent
                if holder is not None and holder.type in (
                    "inc_statement",
                    "dec_statement",
                ):
                    return ("READS_COLUMN", "WRITES_COLUMN")
                if (
                    holder is not None
                    and holder.type == "expression_list"
                    and holder.parent is not None
                    and holder.parent.type == "assignment_statement"
                    and holder.parent.child_by_field_name("left") == holder
                ):
                    operator = holder.parent.child_by_field_name("operator")
                    if operator is not None and operator.text == b"=":
                        return ("WRITES_COLUMN",)
                    return ("READS_COLUMN", "WRITES_COLUMN")
                return ("READS_COLUMN",)
            element = parent.parent if parent is not None else None
            if (
                parent is not None
                and parent.type == "literal_element"
                and element is not None
                and element.type == "keyed_element"
                and element.child_by_field_name("key") == parent
            ):
                literal = element.parent.parent if element.parent else None
                outer = literal
                while (
                    outer is not None
                    and outer.parent is not None
                    and (
                        outer.parent.type
                        in ("unary_expression", "parenthesized_expression")
                    )
                ):
                    outer = outer.parent
                arguments = outer.parent if outer is not None else None
                call = arguments.parent if arguments is not None else None
                function = (
                    call.child_by_field_name("function")
                    if call is not None
                    and call.type == "call_expression"
                    and arguments.type == "argument_list"
                    else None
                )
                if function is not None and function.type == "selector_expression":
                    method = function.child_by_field_name("field").text.decode()
                    index = arguments.named_children.index(outer)
                    if method in GORM_CONDITIONS or (
                        method in GORM_INLINE_CONDITIONS and index > 0
                    ):
                        return ("READS_COLUMN",)
                    if method == "FirstOrCreate" and index > 0:
                        return ("READS_COLUMN", "WRITES_COLUMN")
                counts["literal_keys"] += 1
                return ("WRITES_COLUMN",)
            return ("READS_COLUMN",)

        link_field_accesses(
            gorm_field_at,
            gorm_field_name,
            go_tree_map,
            GORM_COLUMN_ACCESS_RULE,
            gorm_columns_counts,
            go_direction,
            # A struct's fields reach the table only through a *gorm.DB call
            # given the struct (Create, Save, Updates).
            held=lambda node: True,
        )
        # Columns *gorm.DB calls name in strings.
        GORM_FRAGMENTS = {
            "Where": "SELECT 1 FROM {t} WHERE {f}",
            "Or": "SELECT 1 FROM {t} WHERE {f}",
            "Not": "SELECT 1 FROM {t} WHERE {f}",
            "Having": "SELECT 1 FROM {t} WHERE {f}",
            "Select": "SELECT {f} FROM {t}",
            "Pluck": "SELECT {f} FROM {t}",
            "Distinct": "SELECT {f} FROM {t}",
            "Group": "SELECT 1 FROM {t} GROUP BY {f}",
            "Order": "SELECT 1 FROM {t} ORDER BY {f}",
        }
        GORM_MAP_READS = {"Where", "Not", "Or", "First", "Last", "Take", "Find"}
        GORM_MAP_WRITES = {"Updates", "UpdateColumns", "Create"}
        gorm_owners = defaultdict(list)
        for d in result.definitions:
            if d.file.endswith(".go"):
                gorm_owners[d.file].append(d)

        def gorm_key(file, line, column, target, name, writes, method):
            column_target = gorm_table_columns[target].get(name) or next(
                (
                    c
                    for n, c in gorm_table_columns[target].items()
                    if n.lower() == name.lower()
                ),
                None,
            )
            if column_target is None:
                gorm_columns_counts["keys_unknown"] += 1
                return
            gorm_columns_counts["string_keys"] += 1
            link(
                "WRITES_COLUMN" if writes else "READS_COLUMN",
                code(file, _owner_at(gorm_owners[file], file, line, column)),
                column_target,
                GORM_COLUMN_KEY_RULE,
                {"line": line, "column": column, "method": method, "column_name": name},
                labels=("DbColumn", "Contract"),
            )

        for call in facts.calls if gorm_table_columns else ():
            if call.declared != "gorm.io/gorm" or call.receiver != (
                "gorm.io/gorm",
                "DB",
            ):
                continue
            method = call.method
            if not (
                method in GORM_FRAGMENTS
                or method in ("Update", "UpdateColumn")
                or method in GORM_MAP_READS | GORM_MAP_WRITES
            ):
                continue
            chain = (call.file, call.line, call.column)
            targets = gorm_chains.get(chain, set()) & set(gorm_table_columns)
            if len(targets) > 1 and chain in gorm_froms:
                # Table(...) names the table; Find(&rows) only the rows' type.
                clause, named = gorm_froms[chain]
                first = named.get(clause.split(maxsplit=1)[0])
                if first in targets:
                    targets = {first}
            if len(targets) != 1:
                gorm_columns_counts["chain_model_unknown"] += 1
                continue
            target = next(iter(targets))
            line = call.name_line or call.line
            column = call.name_column if call.name_column is not None else call.column
            texts = call.texts[0] if call.texts else None
            if method in ("Update", "UpdateColumn"):
                for text in texts or ():
                    if PLACEHOLDER not in text:
                        gorm_key(call.file, line, column, target, text, True, method)
                continue
            if method in GORM_FRAGMENTS and texts:
                key = target.rsplit("::", 1)[1]
                # An unquoted name folds to lower case in SQL: the schema
                # does too; gorm_key matches it back case-insensitively.
                schema = {key: [c.lower() for c in gorm_table_columns[target]]}
                by_key = {key: target}
                from_clause = key
                if chain in gorm_froms:
                    # Table("t as a").Joins("JOIN u AS b ON ..."): the
                    # fragment's aliases resolve against those tables.
                    from_clause, named = gorm_froms[chain]
                    for name, known in named.items():
                        if known in gorm_table_columns:
                            schema[name] = [
                                c.lower() for c in gorm_table_columns[known]
                            ]
                            by_key[name] = known
                    for known in gorm_table_columns:
                        name = known.rsplit("::", 1)[1]
                        if name not in by_key and re.search(
                            rf"\b{re.escape(name)}\b", from_clause
                        ):
                            schema[name] = [
                                c.lower() for c in gorm_table_columns[known]
                            ]
                            by_key[name] = known
                writes = method == "Select" and chain in gorm_chain_writes
                for text in texts:
                    sql = GORM_FRAGMENTS[method].format(
                        t=from_clause, f=text.replace(PLACEHOLDER, "NULL")
                    )
                    statement = statement_tables(sql)
                    found = (
                        statement_columns(statement, schema)
                        if statement.reader == "sqlglot"
                        else None
                    )
                    if found is None:
                        gorm_columns_counts["fragments_unread"] += 1
                        continue
                    for use in found[0]:
                        gorm_key(
                            call.file,
                            line,
                            column,
                            by_key.get(use.table, target),
                            use.column,
                            writes,
                            method,
                        )
                continue
            # A map[string]... literal argument: its string keys.
            entry = go_tree_map.get(call.file)
            if entry is None:
                continue
            node = entry[1].root_node.descendant_for_point_range(
                (line - 1, column), (line - 1, column)
            )
            node = node.parent.parent if node is not None and node.parent else None
            arguments = (
                node.child_by_field_name("arguments")
                if node is not None and node.type == "call_expression"
                else None
            )
            for argument in arguments.named_children if arguments else ():
                if argument.type == "unary_expression":
                    argument = argument.child_by_field_name("operand")
                if (
                    argument is None
                    or argument.type != "composite_literal"
                    or argument.child_by_field_name("type") is None
                    or argument.child_by_field_name("type").type != "map_type"
                ):
                    continue
                body = argument.child_by_field_name("body")
                for element in body.named_children if body else ():
                    key = element.child_by_field_name("key")
                    if element.type != "keyed_element" or key is None:
                        continue
                    if key.named_children:
                        key = key.named_children[0]
                    if key.type not in (
                        "interpreted_string_literal",
                        "raw_string_literal",
                    ):
                        continue
                    name = key.text.decode("utf-8", "replace")[1:-1]
                    gorm_key(
                        call.file,
                        key.start_point.row + 1,
                        key.start_point.column,
                        target,
                        name,
                        method in GORM_MAP_WRITES,
                        method,
                    )
        # Prisma models and the client calls that use them.
        prisma_targets, prisma_by_accessor = {}, defaultdict(set)
        for model in sorted(prisma, key=lambda m: (m.file, m.line)):
            target = table(model.file, table_key(model.table))
            prisma_targets.setdefault(prisma_accessor(model.model), set()).add(
                (scope(model.file), target)
            )
            prisma_by_accessor[prisma_accessor(model.model)].add(
                (scope(model.file), model)
            )
            link(
                "DECLARES",
                (["File"], f"{repo_url}::{model.file}::file"),
                target,
                PRISMA_MODEL_RULE,
                {"line": model.line, "model": model.model},
            )
            for referenced, columns, to, on_delete in model.foreign_keys:
                foreign_key(
                    model.file,
                    model.line,
                    model.table,
                    referenced,
                    columns,
                    to,
                    on_delete,
                    PRISMA_FOREIGN_KEY_RULE,
                )
        # The column of each Prisma model field: the table's own column
        # from its migrations, else the field's column in the DMMF.
        prisma_models = {(scope(m.file), m.model): m for m in prisma}
        prisma_columns_at = {}
        prisma_counts = Counter()
        for model in sorted(prisma, key=lambda m: (m.file, m.line)):
            owner = table(model.file, table_key(model.table))
            known = table_columns.get(owner)
            by_field = {}
            for field, column in model.columns:
                if known is not None:
                    name = (
                        column
                        if column in known
                        else next(
                            (c for c in known if c.lower() == column.lower()), None
                        )
                    )
                    if name is None:
                        prisma_counts["field_not_a_table_column"] += 1
                        continue
                else:
                    name = column
                    target = f"{owner}::column::{name}"
                    if target not in column_nodes:
                        prisma_counts["columns_declared"] += 1
                        column_nodes[target] = NodeData(
                            ["DbColumn", "Contract"],
                            {
                                "qualified_name": target,
                                "repo_url": repo_url,
                                "name": f"{model.table}.{name}",
                                "display_name": f"{model.table}.{name}",
                                "table": model.table,
                                "column": name,
                                "protocol": "sql",
                                "scope": scope(model.file),
                            },
                        )
                        link(
                            "HAS_COLUMN",
                            (["DbTable", "Contract"], owner),
                            target,
                            PRISMA_COLUMN_RULE,
                            {"field": field},
                            labels=("DbColumn", "Contract"),
                        )
                        link(
                            "DECLARES",
                            (["File"], f"{repo_url}::{model.file}::file"),
                            target,
                            PRISMA_COLUMN_RULE,
                            {"line": model.line, "field": field},
                            labels=("DbColumn", "Contract"),
                        )
                by_field[field] = f"{owner}::column::{name}"
            prisma_columns_at[(scope(model.file), model.model)] = by_field
        orm_counts = {"prisma_linked": 0, "prisma_ambiguous": 0}
        # A caller whose own namespace has a schema the engine did not read
        # is not linked to another namespace's model of the same name.
        unread_scopes = {scope(path) for path in prisma_read.unread}
        if unread_scopes:
            orm_counts["prisma_schema_unread"] = 0
        for file, content, tree in script_trees:
            for use in extract_prisma_client(
                tree, content, file, result.definitions, set(prisma_targets)
            ):
                use_scope = scope(use.file)
                if use_scope in unread_scopes and all(
                    s != use_scope for s, _ in prisma_targets[use.model]
                ):
                    orm_counts["prisma_schema_unread"] += 1
                    continue
                targets = _nearest(prisma_targets[use.model], use_scope)
                if len(targets) != 1:
                    orm_counts["prisma_ambiguous"] += 1
                    continue
                orm_counts["prisma_linked"] += 1
                target = next(iter(targets))
                model = next(
                    m
                    for s_, m in prisma_by_accessor[use.model]
                    if table(m.file, table_key(m.table)) == target
                )
                model_scope = scope(model.file)
                found = prisma_columns(
                    use.call,
                    content,
                    use.method,
                    model,
                    lambda name, at=model_scope: prisma_models.get((at, name)),
                )
                resolved = found.complete
                for name, field, writes, line, column in found.uses:
                    column_target = prisma_columns_at.get((model_scope, name), {}).get(
                        field
                    )
                    if column_target is None:
                        resolved = False
                        prisma_counts["key_not_a_column"] += 1
                        continue
                    prisma_counts["keys"] += 1
                    link(
                        "WRITES_COLUMN" if writes else "READS_COLUMN",
                        code(use.file, use.caller_id),
                        column_target,
                        PRISMA_COLUMN_KEY_RULE,
                        {
                            "field": field,
                            "line": line,
                            "column": column,
                            **(
                                {}
                                if writes
                                else {"filters": (line, column) in found.filtering}
                            ),
                        },
                        labels=("DbColumn", "Contract"),
                    )
                for path, related_name, line, column in found.loads:
                    related = prisma_models.get((model_scope, related_name))
                    if related is None:
                        continue
                    prisma_counts["relation_loads"] += 1
                    link(
                        "READS",
                        code(use.file, use.caller_id),
                        table(related.file, table_key(related.table)),
                        PRISMA_RELATION_LOAD_RULE,
                        {
                            "model": use.model,
                            "line": use.line,
                            "column": use.column,
                            "relation": ".".join(path),
                            "loaded_with": target,
                        },
                    )
                for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                    if used:
                        # A read is resolved when the rows it returns are
                        # only the fields it selects.
                        whole = resolved and (kind == "WRITES" or not found.rows)
                        link(
                            kind,
                            code(use.file, use.caller_id),
                            target,
                            PRISMA_CLIENT_RULE,
                            {
                                "model": use.model,
                                "line": use.line,
                                "column": use.column,
                                **({"columns_resolved": True} if whole else {}),
                            },
                        )
        # Reads of a row's field: the index resolves the property to a
        # scalar of the model's payload type in the generated client.
        if prisma_columns_at:
            owners = defaultdict(list)
            for d in result.definitions:
                owners[d.file].append(d)
            by_model = defaultdict(set)
            for (at, name), model in prisma_models.items():
                by_model[name].add((at, model))
            # Objects written for a Prisma Client input type outside a call
            # (``const where: Prisma.UserWhereInput = {...}``): the index
            # resolves the type to the client's, which names the model.
            for file, content, tree in script_trees:
                typed = prisma_typed_inputs(tree)
                # Later assignments to a typed variable, or to one of its
                # properties, through the index's definition of the name.
                bound = {
                    (file, *binding): (line, column, name)
                    for line, column, name, _, binding in typed
                    if binding is not None
                }
                inputs = [(*t[:4], None) for t in typed if t[3] is not None]
                for line, column, key, key_line, key_column, value in (
                    prisma_assignments(tree, content) if bound else ()
                ):
                    for site in references.definition_sites(file, line, column) or ():
                        if site in bound:
                            inputs.append(
                                (
                                    *bound[site],
                                    value,
                                    None
                                    if key is None
                                    else (key, key_line, key_column),
                                )
                            )
                for line, column, name, value, key in inputs:
                    natives = references.symbols(file, line, column) or ()
                    if not any(
                        re.search(_PRISMA_CLIENT_SCOPE + re.escape(name) + "#$", native)
                        for native in natives
                    ):
                        continue
                    kind = model = None
                    for suffix, what in PRISMA_INPUT_KINDS.items():
                        prefix = name[: -len(suffix)]
                        if name.endswith(suffix) and prefix in by_model:
                            if model is None or len(prefix) > len(model):
                                kind, model = what, prefix
                    candidates = _nearest(by_model.get(model, ()), scope(file))
                    if len(candidates) != 1:
                        prisma_counts["typed_inputs_no_model"] += 1
                        continue
                    model = next(iter(candidates))
                    model_scope = scope(model.file)
                    found = prisma_input_columns(
                        kind,
                        value,
                        content,
                        model,
                        lambda related, at=model_scope: prisma_models.get(
                            (at, related)
                        ),
                        key,
                    )
                    prisma_counts["typed_inputs"] += 1
                    for related, field, writes, at_line, at_column in found.uses:
                        column_target = prisma_columns_at.get(
                            (model_scope, related), {}
                        ).get(field)
                        if column_target is None:
                            prisma_counts["key_not_a_column"] += 1
                            continue
                        prisma_counts["typed_input_keys"] += 1
                        link(
                            "WRITES_COLUMN" if writes else "READS_COLUMN",
                            code(
                                file, _owner_at(owners[file], file, at_line, at_column)
                            ),
                            column_target,
                            PRISMA_COLUMN_KEY_RULE,
                            {
                                "field": field,
                                "line": at_line,
                                "column": at_column,
                                "input_type": name,
                            },
                            labels=("DbColumn", "Contract"),
                        )
            for file, line, column, native in references.references_matching(
                lambda native: _PRISMA_PAYLOAD.search(native) is not None
            ):
                match = _PRISMA_PAYLOAD.search(native)
                model_name = match.group(1) or match.group(2)
                field = match.group(3)
                candidates = _nearest(by_model.get(model_name, ()), scope(file))
                if len(candidates) != 1:
                    prisma_counts[
                        "row_reads_ambiguous" if candidates else "row_reads_no_model"
                    ] += 1
                    continue
                model = next(iter(candidates))
                column_target = prisma_columns_at.get(
                    (scope(model.file), model.model), {}
                ).get(field)
                if column_target is None:
                    prisma_counts["row_reads_not_a_column"] += 1
                    continue
                prisma_counts["row_reads"] += 1
                tool, receipt = references.tool(file)
                link(
                    "READS_COLUMN",
                    code(file, _owner_at(owners[file], file, line, column)),
                    column_target,
                    PRISMA_COLUMN_READ_RULE,
                    {
                        "field": field,
                        "line": line,
                        "column": column,
                        "indexer": tool,
                        "receipt": receipt,
                    },
                    labels=("DbColumn", "Contract"),
                )
        # TypeORM entities and the repositories of them.
        typeorm_mappings, typeorm_uses, typeorm_children = [], [], []
        for file, content, tree in script_trees:
            found = extract_typeorm(tree, content, file, result.definitions)
            typeorm_mappings.extend(found[0])
            typeorm_uses.extend(found[1])
            typeorm_children.extend(found[2])
        # Entities a call names as text (getRepository<E>(id, 'e')).
        # Names of stored data given as text, through the project's own
        # helpers (deepthought.analysis.tools.data_contracts.name_texts).
        typeorm_named, typeorm_texts, table_texts, typeorm_named_counts = (
            _name_texts(result, references, script_trees, go_trees, families)
            if (families := _name_text_families(script_trees, go_trees))
            else ({}, [], [], {})
        )
        # An @Entity without a name: TypeORM's DefaultNamingStrategy at the
        # release the project pins.
        # A project's own naming strategy names what the options leave out.
        custom_naming = (typeorm_mappings or typeorm_named) and any(
            b"namingStrategy" in content for _, content, _ in script_trees
        )
        naming_strategy, naming_strategy_unread = (
            typeorm_project_strategy(
                root, [(file, content) for file, content, _ in script_trees]
            )
            if custom_naming
            else (None, None)
        )
        # Options only in comments, tests, or of another library's
        # namingStrategy: TypeORM's own default names.
        custom_naming = custom_naming and (
            naming_strategy is not None or naming_strategy_unread is not None
        )
        typeorm_names, typeorm_naming_unread = typeorm_table_names(
            root,
            sorted(
                {(m.file, m.name) for m in typeorm_mappings if m.table is None}
                | {(file, name) for name, file, _, _ in typeorm_named.values()}
            ),
            strategy=naming_strategy,
        )
        typeorm_mappings = [
            m
            if m.table is not None
            else replace(
                m,
                table=table_key(
                    (f"{m.schema}." if m.schema else "") + typeorm_names[m.file, m.name]
                ),
            )
            for m in typeorm_mappings
            if m.table is not None or (m.file, m.name) in typeorm_names
        ]
        typeorm_targets, typeorm_by_model = {}, {}
        for mapping in typeorm_mappings:
            target = table(mapping.file, mapping.table)
            typeorm_by_model[mapping.model_id] = target
            typeorm_targets.setdefault(mapping.name, set()).add(
                (scope(mapping.file), target)
            )
            link(
                "MAPS_TO",
                symbol(mapping.model_id),
                target,
                TYPEORM_TABLE_RULE if mapping.explicit else TYPEORM_DEFAULT_RULE,
                {"line": mapping.line, "column": mapping.column},
            )
        # A @ChildEntity is stored in the table of the entity it extends,
        # through any number of child levels.
        pending = list(typeorm_children)
        while pending:
            waiting = []
            for child in pending:
                bases = _nearest(
                    typeorm_targets.get(child.base, set()), scope(child.file)
                )
                if len(bases) != 1:
                    waiting.append(child)
                    continue
                target = next(iter(bases))
                typeorm_targets.setdefault(child.name, set()).add(
                    (scope(child.file), target)
                )
                typeorm_by_model[child.model_id] = target
                link(
                    "MAPS_TO",
                    symbol(child.model_id),
                    target,
                    TYPEORM_CHILD_RULE,
                    {"base": child.base, "line": child.line, "column": child.column},
                )
            if len(waiting) == len(pending):
                break
            pending = waiting
        typeorm_child_counts = {
            "linked": len(typeorm_children) - len(pending),
            "base_not_an_entity": len(pending),
        }
        # An entity class without its own mapping that a call names as text:
        # the table TypeORM's naming gives that name.
        for entity, (name, file, line, column) in sorted(typeorm_named.items()):
            if entity in typeorm_by_model:
                typeorm_named_counts["mapped_already"] = (
                    typeorm_named_counts.get("mapped_already", 0) + 1
                )
                continue
            named_table = typeorm_names.get((file, name))
            if named_table is None:
                typeorm_named_counts["no_table_name"] = (
                    typeorm_named_counts.get("no_table_name", 0) + 1
                )
                continue
            target = table(definitions[entity].file, table_key(named_table))
            typeorm_by_model[entity] = target
            typeorm_named_counts["linked"] = typeorm_named_counts.get("linked", 0) + 1
            link(
                "MAPS_TO",
                symbol(entity),
                target,
                TYPEORM_NAMED_RULE,
                {"entity_name": name, "file": file, "line": line, "column": column},
            )
        # A repository fetched by text alone: TypeORM finds the entity whose
        # name (its class name) or table is that text; the caller reads or
        # writes that table as the method called on the result says.
        typeorm_tables = defaultdict(set)
        for mapping in typeorm_mappings:
            typeorm_tables[mapping.table].add(
                (scope(mapping.file), typeorm_by_model[mapping.model_id])
            )
        for found in typeorm_texts:
            file, text = found.file, found.text
            targets = _nearest(
                typeorm_targets.get(text, set())
                | typeorm_tables.get(table_key(text), set()),
                scope(file),
            )
            if len(targets) != 1:
                typeorm_named_counts["text_not_an_entity"] = (
                    typeorm_named_counts.get("text_not_an_entity", 0) + 1
                )
                continue
            typeorm_named_counts["text_linked"] = (
                typeorm_named_counts.get("text_linked", 0) + 1
            )
            for kind in sorted(found.kinds):
                link(
                    kind,
                    code(file, found.caller_id),
                    next(iter(targets)),
                    TYPEORM_TEXT_RULE,
                    {"entity_name": text, "line": found.line, "column": found.column},
                )
        # A table named as text where xorm or GORM takes one (Table), through
        # the project's helpers: the caller reads or writes it as the chain
        # after the library call says.
        for found in table_texts:
            name = _builder_table(found.text)
            if name is None:
                typeorm_named_counts["table_text_unread"] = (
                    typeorm_named_counts.get("table_text_unread", 0) + 1
                )
                continue
            typeorm_named_counts["table_text_linked"] = (
                typeorm_named_counts.get("table_text_linked", 0) + 1
            )
            target = table(found.file, table_key(name))
            for kind in sorted(found.kinds):
                link(
                    kind,
                    code(found.file, found.caller_id),
                    target,
                    TABLE_TEXT_RULE,
                    {
                        "library": found.family,
                        "table_text": found.text,
                        "line": found.line,
                        "column": found.column,
                    },
                )
        # The columns of each entity's properties, through the classes it
        # extends; a property a base class declares is shared by the
        # entities that extend it.
        typeorm_columns = Counter()
        typeorm_classes = defaultdict(list)
        for file, content, tree in script_trees:
            for found in extract_typeorm_classes(tree, content, file):
                typeorm_classes[found.name].append(found)
        if custom_naming:
            typeorm_columns["naming_strategy_set"] = 1
            if naming_strategy is not None:
                typeorm_columns["naming_strategy_run"] = 1

        def typeorm_class(name, file):
            """The class ``name`` that ``file`` sees: its own, else the one
            of its namespace, else the repository's only one."""
            found = typeorm_classes.get(name, [])
            own = [c for c in found if c.file == file] or [
                c for c in found if scope(c.file) == scope(file)
            ]
            found = own or found
            return found[0] if len(found) == 1 else None

        entity_tables = [
            (m.file, m.name, typeorm_by_model[m.model_id]) for m in typeorm_mappings
        ]
        entity_tables += [
            (c.file, c.name, typeorm_by_model[c.model_id])
            for c in typeorm_children
            if c.model_id in typeorm_by_model
        ]
        # (file, line, column) of a property -> {table: column}
        typeorm_property_at = defaultdict(dict)
        # table -> {property: (column or None, related)}
        typeorm_fields = {}
        # table -> {property} of the relations it loads with every find
        typeorm_eager = defaultdict(set)
        typeorm_property_name = {}
        requests, planned = set(), []
        for file, name, owner in entity_tables:
            chain, seen, at = [], set(), typeorm_class(name, file)
            while at is not None and (at.file, at.name) not in seen:
                seen.add((at.file, at.name))
                chain.append(at)
                at = typeorm_class(at.base, at.file) if at.base else None
            if not chain:
                typeorm_columns["entity_class_not_read"] += 1
                continue
            properties = {}
            for cls in reversed(chain):
                for prop in cls.properties:
                    properties[prop.name] = (cls, prop)
            fields = typeorm_fields.setdefault(owner, {})
            for cls, prop in properties.values():
                if prop.kind == "relation":
                    fields[prop.name] = (None, (cls.file, prop.target))
                    if prop.eager:
                        typeorm_eager[owner].add(prop.name)
                    if not prop.owning:
                        continue
                    if prop.custom is not None:
                        planned.append((owner, cls, prop, prop.custom, None))
                        continue
                    referenced = prop.referenced
                    if referenced is None:
                        related = (
                            typeorm_class(prop.target, cls.file)
                            if prop.target
                            else None
                        )
                        primaries = []
                        while related is not None and not primaries:
                            primaries = [
                                p for p in related.properties if p.kind == "primary"
                            ]
                            related = (
                                typeorm_class(related.base, related.file)
                                if related.base and not primaries
                                else None
                            )
                        if len(primaries) != 1:
                            typeorm_columns["join_column_unknown"] += 1
                            continue
                        referenced = primaries[0].name
                    request = ("join", prop.name, referenced)
                else:
                    request = ("column", prop.name, prop.custom, ())
                if custom_naming and naming_strategy is None and prop.custom is None:
                    typeorm_columns["named_by_project_strategy"] += 1
                    continue
                requests.add((cls.file, request))
                planned.append((owner, cls, prop, None, request))
        column_names_found, column_naming_unread = typeorm_column_names(
            root, sorted(requests, key=str), strategy=naming_strategy
        )
        for path, reason in sorted(column_naming_unread.items()):
            typeorm_naming_unread.setdefault(path, reason)
        typeorm_keys = []  # (table, file, relation, referenced property)
        for owner, cls, prop, custom, request in planned:
            name = (
                custom
                if custom is not None
                else column_names_found.get((cls.file, request))
            )
            if name is None:
                typeorm_columns["naming_unread"] += 1
                continue
            known = table_columns.get(owner)
            if known is not None:
                column = (
                    name
                    if name in known
                    else next((c for c in known if c.lower() == name.lower()), None)
                )
                if column is None:
                    typeorm_columns["not_a_table_column"] += 1
                    continue
            else:
                column = name
            target = f"{owner}::column::{column}"
            if known is None and target not in column_nodes:
                table_label = owner.rsplit("::", 1)[-1]
                column_nodes[target] = NodeData(
                    ["DbColumn", "Contract"],
                    {
                        "qualified_name": target,
                        "repo_url": repo_url,
                        "name": f"{table_label}.{column}",
                        "display_name": f"{table_label}.{column}",
                        "table": table_label,
                        "column": column,
                        "protocol": "sql",
                        "scope": scope(cls.file),
                    },
                )
                link(
                    "HAS_COLUMN",
                    (["DbTable", "Contract"], owner),
                    target,
                    TYPEORM_COLUMN_RULE,
                    {"property": prop.name},
                    labels=("DbColumn", "Contract"),
                )
                link(
                    "DECLARES",
                    (["File"], f"{repo_url}::{cls.file}::file"),
                    target,
                    TYPEORM_COLUMN_RULE,
                    {"line": prop.line, "property": prop.name},
                    labels=("DbColumn", "Contract"),
                )
                typeorm_columns["columns_declared"] += 1
            typeorm_columns["columns"] += 1
            if prop.kind == "relation":
                typeorm_keys.append(
                    (owner, cls.file, prop, request[2] if request else prop.referenced)
                )
            typeorm_property_at[(cls.file, prop.line, prop.column)][owner] = target
            typeorm_property_name[(cls.file, prop.line, prop.column)] = prop.name
            typeorm_fields[owner][prop.name] = (
                target,
                typeorm_fields[owner].get(prop.name, (None, None))[1],
            )
        # A relation's related entity, as its table.
        owner_of_class = defaultdict(set)
        for file, name, owner in entity_tables:
            owner_of_class[name].add((file, owner))
        for fields in typeorm_fields.values():
            for name, (column, related) in list(fields.items()):
                if related is None:
                    continue
                at, target_name = related
                owners = owner_of_class.get(target_name, set())
                near = [o for f, o in owners if scope(f) == scope(at)] or [
                    o for _, o in owners
                ]
                fields[name] = (column, near[0] if len(set(near)) == 1 else None)
        # A relation holding a foreign key is its table's foreign key.
        for owner, file, prop, referenced in typeorm_keys:
            column, related = typeorm_fields[owner].get(prop.name, (None, None))
            if column is None or related is None:
                continue
            link(
                "REFERENCES_TABLE",
                (["DbTable", "Contract"], owner),
                related,
                TYPEORM_FOREIGN_KEY_RULE,
                {
                    "file_path": file,
                    "line": prop.line,
                    "columns": [column.rpartition("::column::")[2]],
                    "referenced_columns": [referenced] if referenced else [],
                },
            )
        # Accesses of a column property, through the index.
        typeorm_unattributed, typeorm_sites = set(), set()

        def typeorm_method_owner(file, name):
            """The TypeORM class whose method the index resolves ``name``
            (a called method's name node) to, else None."""
            for symbol in (
                references.symbols(
                    file, name.start_point.row + 1, name.start_point.column
                )
                or ()
            ):
                match = TYPEORM_METHOD_SYMBOL.fullmatch(symbol)
                if match is not None:
                    return match.group(1)
                if _TYPEORM_BUILDER_METHOD_SYMBOL.fullmatch(symbol):
                    return "QueryBuilder"
            return None

        def typeorm_type_kind(file, node):
            """ "read" for a type the index resolves to one of TypeORM's
            find option types, "write" for DeepPartial and
            QueryDeepPartialEntity, else None."""
            for symbol in (
                references.symbols(
                    file, node.start_point.row + 1, node.start_point.column
                )
                or ()
            ):
                match = _TYPEORM_TYPE_SYMBOL.fullmatch(symbol)
                if match is None:
                    continue
                if match.group(1).startswith("Find"):
                    return "read"
                if match.group(1) in ("DeepPartial", "QueryDeepPartialEntity"):
                    return "write"
            return None

        def typeorm_parameter_kind(file, name, index):
            """typeorm_type_kind of the declared type of parameter ``index``
            of the function the index resolves the called ``name`` to."""
            for site in (
                references.definition_sites(
                    file, name.start_point.row + 1, name.start_point.column
                )
                or ()
            ):
                entry = trees_by_file.get(site[0])
                if entry is None:
                    continue
                at = entry.root_node.descendant_for_point_range(
                    (site[1] - 1, site[2]), (site[1] - 1, site[2])
                )
                holder = at.parent if at is not None else None
                parameters = (
                    holder.child_by_field_name("parameters")
                    if holder is not None
                    else None
                )
                if parameters is None:
                    continue
                listed = [
                    p
                    for p in parameters.named_children
                    if p.type in ("required_parameter", "optional_parameter")
                ]
                if index >= len(listed):
                    continue
                annotation = listed[index].child_by_field_name("type")
                if annotation is not None and annotation.named_children:
                    annotation = annotation.named_children[0]
                if annotation is not None and annotation.type == "generic_type":
                    annotation = annotation.child_by_field_name("name")
                if annotation is not None and annotation.type == "type_identifier":
                    kind = typeorm_type_kind(site[0], annotation)
                    if kind is not None:
                        return kind
            return None

        if typeorm_property_at:
            owners_by_file = defaultdict(list)
            for d in result.definitions:
                owners_by_file[d.file].append(d)
            trees_by_file = {file: tree for file, _, tree in script_trees}
            contents_by_file = {file: content for file, content, _ in script_trees}
            for file, line, column, site in references.references_to(
                typeorm_property_at
            ):
                holders = typeorm_property_at[site]
                tree = trees_by_file.get(file)
                at = (
                    tree.root_node.descendant_for_point_range(
                        (line - 1, column), (line - 1, column)
                    )
                    if tree is not None
                    else None
                )
                while at is not None and at.type not in ("type_query", "program"):
                    at = at.parent
                if at is not None and at.type == "type_query":
                    # ``typeof row.kind`` names a type, not a value.
                    continue
                if len(holders) != 1:
                    typeorm_columns["accesses_unattributed"] += 1
                    typeorm_unattributed.update(holders.values())
                    continue
                writes = False
                tree = trees_by_file.get(file)
                keyed = (
                    typeorm_key_access(
                        tree,
                        contents_by_file[file],
                        line,
                        column,
                        lambda name, file=file: typeorm_method_owner(file, name),
                        lambda node, file=file: typeorm_type_kind(file, node),
                        lambda name, index, file=file: typeorm_parameter_kind(
                            file, name, index
                        ),
                    )
                    if tree is not None
                    else None
                )
                if keyed is not None:
                    writes = keyed == "write"
                    typeorm_columns["keys"] += 1
                elif tree is not None:
                    node = tree.root_node.descendant_for_point_range(
                        (line - 1, column), (line - 1, column)
                    )
                    access = node.parent if node is not None else None
                    holder = access.parent if access is not None else None
                    writes = (
                        access is not None
                        and access.type == "member_expression"
                        and holder is not None
                        and holder.type
                        in ("assignment_expression", "augmented_assignment_expression")
                        and holder.child_by_field_name("left") == access
                    )
                typeorm_columns["writes" if writes else "reads"] += 1
                typeorm_sites.add((file, line, column))
                tool, receipt = references.tool(file)
                link(
                    "WRITES_COLUMN" if writes else "READS_COLUMN",
                    code(file, _owner_at(owners_by_file[file], file, line, column)),
                    next(iter(holders.values())),
                    TYPEORM_COLUMN_ACCESS_RULE,
                    {
                        "line": line,
                        "property": typeorm_property_name[site],
                        "column": column,
                        "indexer": tool,
                        "receipt": receipt,
                    },
                    labels=("DbColumn", "Contract"),
                )
        for name in typeorm_unattributed:
            if name in column_nodes:
                column_nodes[name].properties["reads_unattributed"] = True
        orm_counts.update(typeorm_linked=0, typeorm_not_an_entity=0)
        # In files a scip-typescript index covers, TypeORM's own repository
        # and entity manager calls are read through the index (below), and
        # the decorator-level name rule is not used.
        # Where the index records no symbol, or only a local one, at the
        # getRepository or InjectRepository name, it could not type the call
        # (its imports did not resolve, as in a package importing its own
        # unbuilt dist): the index read nothing there, and the run counts
        # it (typeorm_index_unresolved).
        # Where the index did type it, the name rule waits for the index's
        # reading (below) and links only where that reading linked nothing
        # in the same file to the entity's table, or left a repository
        # call there whose entity it could not tell (the checker did not
        # type its receiver): typeorm_name_rule_kept counts those.
        orm_counts.update(
            typeorm_name_rule_replaced=0,
            typeorm_name_rule_kept=0,
            typeorm_index_unresolved=0,
        )
        typeorm_waiting, typeorm_scip_linked, typeorm_scip_unknown = [], set(), set()

        def typeorm_name_rule(use, waited=False):
            targets = _nearest(typeorm_targets.get(use.model, set()), scope(use.file))
            if len(targets) != 1:
                orm_counts["typeorm_not_an_entity"] += 1
                return
            target = next(iter(targets))
            if waited:
                if (
                    use.file not in typeorm_scip_unknown
                    and (use.file, target) in typeorm_scip_linked
                ):
                    orm_counts["typeorm_name_rule_replaced"] += 1
                    return
                orm_counts["typeorm_name_rule_kept"] += 1
            orm_counts["typeorm_linked"] += 1
            source = code(use.file, use.caller_id)
            kinds = ("READS",) * use.reads + ("WRITES",) * use.writes
            for kind in kinds:
                link(
                    kind,
                    source,
                    target,
                    TYPEORM_REPOSITORY_RULE,
                    {"entity": use.model, "line": use.line, "column": use.column},
                )

        for use in typeorm_uses:
            if references.covers(use.file):
                called = references.symbols(
                    use.file, use.callee_line, use.callee_column
                )
                if any(not c.startswith("local ") for c in called or ()):
                    typeorm_waiting.append(use)
                    continue
                orm_counts["typeorm_index_unresolved"] += 1
            typeorm_name_rule(use)
        typeorm_scip_counts = {
            "linked": 0,
            "no_scip_index": 0,
            "not_typeorm": 0,
            "entity_unknown": 0,
            "not_an_entity": 0,
            "builders": 0,
            "relation_builders": 0,
            "generic_bindings": 0,
        }

        def typeorm_loads(owner, keyed):
            """(table, relation path, eager) of each relation a find of
            ``owner`` loads: the ones its ``relations`` option names, its
            eager relations, and the eager relations of each loaded entity."""
            found, queue = {}, []
            if keyed.eager:
                queue.extend(((name,), owner, True) for name in typeorm_eager[owner])
            for path, _, _ in keyed.loads:
                queue.append((path, owner, False))
            while queue:
                path, at, eager = queue.pop(0)
                related = at
                for step in path:
                    related = typeorm_fields.get(related, {}).get(step, (None, None))[1]
                    if related is None:
                        break
                if related is None or ".".join(path) in found:
                    continue
                found[".".join(path)] = (related, eager)
                if keyed.eager and len(path) < 8:
                    queue.extend(
                        ((*path, name), owner, True)
                        for name in sorted(typeorm_eager[related])
                    )
            return [(t, p, e) for p, (t, e) in sorted(found.items())]

        def typeorm_keys(call, content, node, method, owner, chain, manager=False):
            """Read a repository call's (or query builder's) keys and link
            the columns they name; returns the TypeormColumns."""
            keyed = typeorm_call_columns(
                node, content, method, owner, typeorm_fields, manager, chain
            )
            owners = list(_of_file(result.definitions, call.file))
            for ent, name, sets, line, column in keyed.uses:
                if (call.file, line, column) in typeorm_sites:
                    continue
                typeorm_columns["call_keys"] += 1
                link(
                    "WRITES_COLUMN" if sets else "READS_COLUMN",
                    code(call.file, _owner_at(owners, call.file, line, column)),
                    typeorm_fields[ent][name][0],
                    TYPEORM_COLUMN_KEY_RULE,
                    {
                        "line": line,
                        "column": column,
                        "method": call.method
                        if method != "builder"
                        else "createQueryBuilder",
                        "property": name,
                        **(
                            {"entity_written_whole": True}
                            if (line, column) in keyed.whole
                            else {}
                        ),
                    },
                    labels=("DbColumn", "Contract"),
                )
            return keyed

        if typeorm_mappings or typeorm_children or typeorm_named:
            ts_trees = {file: (content, tree) for file, content, tree in script_trees}
            candidates = [
                call
                for file, content, tree in script_trees
                for call in extract_typeorm_calls(
                    tree, content, file, result.definitions
                )
            ]
            # A call to the project's own override of a TypeORM repository
            # method (class X extends Repository) is that method's call.
            typeorm_references = OverridingReferences(
                references,
                re.compile(
                    f"{TYPEORM_METHOD_SYMBOL.pattern}|{_TYPEORM_BUILDER_START.pattern}"
                ),
            )
            receiver_entities = _checked_receivers(
                self.repo_path, result, typeorm_references, candidates
            )
            typeorm_scip_counts["receiver_packages"] = receiver_entities.packages
            for call in candidates:
                content, tree = ts_trees[call.file]
                if call.method == "createQueryBuilder":
                    status, builder = typeorm_builder(
                        typeorm_references, ts_trees, call, receiver_entities
                    )
                    if status != "resolved":
                        typeorm_scip_counts[status] += 1
                        continue
                    if builder.table is not None:
                        targets = [table(call.file, table_key(builder.table))]
                    else:
                        targets = sorted(
                            {
                                typeorm_by_model[e.id]
                                for e in builder.entities
                                if e.id in typeorm_by_model
                            },
                            key=str,
                        )
                    if len(targets) != 1:
                        typeorm_scip_counts["not_an_entity"] += 1
                        continue
                    typeorm_scip_counts["linked"] += 1
                    typeorm_scip_counts["builders"] += 1
                    typeorm_scip_linked.add((call.file, targets[0]))
                    tool, receipt = references.tool(call.file)
                    properties = {
                        "method": call.method,
                        "line": call.line,
                        "column": call.column,
                        "indexer": tool,
                        "receipt": receipt,
                    }
                    if targets[0] in typeorm_fields:
                        keyed = typeorm_keys(
                            call,
                            content,
                            None,
                            "builder",
                            targets[0],
                            builder.chain,
                        )
                        # A reading builder's columns are SQL text, not read here.
                        properties["columns_resolved"] = (
                            keyed.complete and builder.writes
                        )
                    link(
                        "WRITES" if builder.writes else "READS",
                        code(call.file, call.caller_id),
                        targets[0],
                        TYPEORM_SCIP_RULE,
                        properties,
                    )
                    continue
                status, entities = typeorm_call_entities(
                    typeorm_references, ts_trees, call, receiver_entities
                )
                if status != "resolved":
                    typeorm_scip_counts[status] += 1
                    if status == "entity_unknown":
                        typeorm_scip_unknown.add(call.file)
                    continue
                targets = sorted(
                    {
                        typeorm_by_model[e.id]
                        for e in entities
                        if e.id in typeorm_by_model
                    },
                    key=str,
                )
                if len(targets) != 1:
                    typeorm_scip_counts["not_an_entity"] += 1
                    continue
                typeorm_scip_counts["linked"] += 1
                typeorm_scip_linked.add((call.file, targets[0]))
                tool, receipt = references.tool(call.file)
                writes = call.method in _TYPEORM_WRITES
                properties = {
                    "method": call.method,
                    "line": call.line,
                    "column": call.column,
                    "indexer": tool,
                    "receipt": receipt,
                }
                node = tree.root_node.descendant_for_point_range(
                    (call.line - 1, call.column), (call.line - 1, call.column)
                )
                while node is not None and node.type != "call_expression":
                    node = node.parent
                if targets[0] in typeorm_fields and node is not None:
                    manager = any(
                        "/`EntityManager.d.ts`/EntityManager#" in symbol
                        for symbol in references.symbols(
                            call.file, call.line, call.column
                        )
                        or ()
                    )
                    keyed = typeorm_keys(
                        call, content, node, call.method, targets[0], (), manager
                    )
                    properties["columns_resolved"] = keyed.complete and (
                        writes or not keyed.rows
                    )
                    typeorm_columns["call_keys_resolved"] += properties[
                        "columns_resolved"
                    ]
                    if call.method in _TYPEORM_ROW_METHODS:
                        for related, path, eager in typeorm_loads(targets[0], keyed):
                            typeorm_columns["relation_loads"] += 1
                            link(
                                "READS",
                                code(call.file, call.caller_id),
                                related,
                                TYPEORM_RELATION_LOAD_RULE,
                                {
                                    "method": call.method,
                                    "line": call.line,
                                    "column": call.column,
                                    "relation": path,
                                    "eager": eager,
                                    "loaded_with": targets[0],
                                },
                            )
                link(
                    "WRITES" if writes else "READS",
                    code(call.file, call.caller_id),
                    targets[0],
                    TYPEORM_SCIP_RULE,
                    properties,
                )
            # A generic class's lookups typed by its type parameter read or
            # write the table of the entity each class binding it names.
            bindings = getattr(receiver_entities, "bindings", {})
            for (bound, entity), lookups in sorted(
                bindings.items(), key=lambda item: (item[0][0].id, item[0][1].id)
            ):
                target = typeorm_by_model.get(entity.id)
                if target is None:
                    continue
                typeorm_scip_counts["generic_bindings"] += 1
                for kind in sorted({kind for _, kind, _ in lookups}):
                    link(
                        kind,
                        code(bound.file, bound.id),
                        target,
                        TYPEORM_GENERIC_RULE,
                        {
                            "line": bound.line,
                            "column": bound.column,
                            "generic": sorted({o.symbol for o, _, _ in lookups}),
                            "methods": sorted({m for _, k, m in lookups if k == kind}),
                        },
                    )
        for use in typeorm_waiting:
            typeorm_name_rule(use, waited=True)
        # Sequelize: migrations, models and their static calls.
        sequelize_models, sequelize_inits, sequelize_uses, defines = [], {}, [], []
        for path in _sql_files(root, include, exclude, ".json"):
            if not path.endswith("config/config.json"):
                continue
            content = (root / path).read_bytes()
            try:
                config = json.loads(content)
            except ValueError:
                continue
            stack = [config]
            while stack:
                value = stack.pop()
                if isinstance(value, dict):
                    for key, item in sorted(value.items()):
                        if key == "define":
                            digests[path] = sha256(content).hexdigest()
                            defines.append(
                                tuple(
                                    sorted(
                                        (
                                            k,
                                            v
                                            if isinstance(v, bool)
                                            else SEQUELIZE_UNKNOWN,
                                        )
                                        for k, v in item.items()
                                        if k in ("freezeTableName", "underscored")
                                    )
                                )
                                if isinstance(item, dict)
                                else None
                            )
                        else:
                            stack.append(item)
                elif isinstance(value, list):
                    stack.extend(value)
        script_files = {c.file for c in result.coverage}
        ts_paths = {}
        for path in _sql_files(root, include, exclude, "tsconfig.json"):
            content = (root / path).read_bytes()
            found = read_tsconfig_paths(path, content)
            if found is not None:
                digests[path] = sha256(content).hexdigest()
                ts_paths[path.rpartition("/")[0]] = found
        # Workspace packages, for imports of a sibling package by name.
        workspace_packages, ts_outputs, manifests = [], {}, []
        for path in _sql_files(root, include, exclude, ".json"):
            name = path.rpartition("/")[2]
            if name != "package.json" and not re.fullmatch(
                r"tsconfig(?:\.[\w-]+)*\.json", name
            ):
                continue
            content = (root / path).read_bytes()
            if name == "package.json":
                manifests.append((path, content))
                found = read_package_entries(path, content)
                if found is not None:
                    workspace_packages.append(found)
                    digests[path] = sha256(content).hexdigest()
                continue
            found = read_tsconfig_out(path, content)
            if found is not None:
                digests[path] = sha256(content).hexdigest()
                ts_outputs.setdefault(path.rpartition("/")[0], []).append(found)
        linked_packages = workspace_links(manifests)
        import_cache = {}

        def resolve_import(file, module):
            """The repository file a script import names: a relative path, a
            tsconfig ``paths`` alias or a workspace package."""
            key = (file, module)
            if key not in import_cache:
                import_cache[key] = (
                    resolve_script_module(file, module, script_files)
                    or resolve_script_alias(file, module, script_files, ts_paths)
                    or resolve_workspace_module(
                        file,
                        module,
                        script_files,
                        workspace_packages,
                        ts_outputs,
                        linked_packages,
                    )
                )
            return import_cache[key]

        for file, content, tree in script_trees:
            models, inits, created, uses = extract_sequelize(
                tree, content, file, result.definitions
            )
            sequelize_models.extend(models)
            for name, options in inits.items():
                sequelize_inits[file, name] = options
            sequelize_uses.extend(uses)
            defines.extend(sequelize_define_options(tree.root_node, content))
            for name, line in created:
                link(
                    "DECLARES",
                    code(file, None),
                    table(file, table_key(name)),
                    SEQUELIZE_MIGRATION_RULE,
                    {"line": line},
                )
        sequelize_tables, sequelize_unresolved = resolve_sequelize(
            sequelize_models,
            sequelize_inits,
            merge_sequelize_defines(defines),
            scope,
            resolve_import,
        )
        sequelize_targets = {}
        for index, (name, how, names) in sorted(sequelize_tables.items()):
            model = sequelize_models[index]
            target = table(model.file, name)
            for alias in names:
                sequelize_targets.setdefault(alias, set()).add(
                    (scope(model.file), target)
                )
            link(
                "MAPS_TO",
                code(model.file, model.model_id),
                target,
                SEQUELIZE_TABLE_RULE if how == "explicit" else SEQUELIZE_DEFAULT_RULE,
                {"model": model.name, "line": model.line, "column": model.column},
            )
        sequelize_counts = {"linked": 0, "not_a_model": 0}
        for use in sequelize_uses:
            targets = _nearest(sequelize_targets.get(use.model, set()), scope(use.file))
            if len(targets) != 1:
                sequelize_counts["not_a_model"] += 1
                continue
            sequelize_counts["linked"] += 1
            source = code(use.file, use.caller_id)
            for path, name in use.includes:
                included = _nearest(sequelize_targets.get(name, set()), scope(use.file))
                if len(included) != 1:
                    continue
                sequelize_counts["includes"] = sequelize_counts.get("includes", 0) + 1
                link(
                    "READS",
                    source,
                    next(iter(included)),
                    SEQUELIZE_INCLUDE_RULE,
                    {
                        "model": use.model,
                        "line": use.line,
                        "column": use.column,
                        "relation": ".".join(path),
                        "loaded_with": next(iter(targets)),
                    },
                )
            for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                if used:
                    link(
                        kind,
                        source,
                        next(iter(targets)),
                        SEQUELIZE_CALL_RULE,
                        {"model": use.model, "line": use.line, "column": use.column},
                    )
        # Mongoose: models, their collections and static calls.
        mongoose_files, mongoose_specs = {}, []
        # {directory of a package.json: (its content, the modules it depends
        # on)}, for gates on a package's dependencies.
        node_manifests = {}
        for path in _sql_files(root, include, exclude, "package.json"):
            if not path.endswith("package.json"):
                continue
            content = (root / path).read_bytes()
            try:
                manifest = json.loads(content)
            except ValueError:
                continue
            if not isinstance(manifest, dict):
                continue
            for section in ("dependencies", "devDependencies", "peerDependencies"):
                spec = (manifest.get(section) or {}).get("mongoose")
                if isinstance(spec, str):
                    digests[path] = sha256(content).hexdigest()
                    mongoose_specs.append(spec)
            node_manifests[path.rpartition("/")[0]] = (
                path,
                content,
                {
                    module
                    for section in (
                        "dependencies",
                        "devDependencies",
                        "peerDependencies",
                        "optionalDependencies",
                    )
                    if isinstance(manifest.get(section), dict)
                    for module in manifest[section]
                },
            )

        def dependents(modules):
            """Directories of package.json files depending on one of the
            modules; each such manifest becomes evidence of the analysis."""
            found = set()
            for directory, (path, content, used) in node_manifests.items():
                if used & set(modules):
                    digests[path] = sha256(content).hexdigest()
                    found.add(directory)
            return found

        def enclosing(directories, path):
            """The nearest directory of the set enclosing the file (Node
            resolves a dependency from there), or None."""
            directory = path.rpartition("/")[0]
            while True:
                if directory in directories:
                    return directory
                if not directory:
                    return None
                directory = directory.rpartition("/")[0]

        mongodb_packages = dependents(MONGODB_MODULES)
        for file, content, tree in script_trees:
            found = extract_mongoose(tree, content, file, result.definitions)
            if found is not None:
                mongoose_files[file] = found
        mongoose_tables, mongoose_unresolved, mongoose_model = resolve_mongoose(
            mongoose_files,
            mongoose_majors(mongoose_specs),
            resolve_import,
            scope,
        )
        mongoose_targets = {}
        for (file, index), (name, how, base) in sorted(mongoose_tables.items()):
            model = mongoose_files[file].models[index]
            target = table(file, table_key(name))
            mongoose_targets[file, index] = target
            extra = {"model": model.name, "line": model.line, "column": model.column}
            if base is not None:
                extra["discriminator_of"] = mongoose_files[base[0]].models[base[1]].name
            link(
                "MAPS_TO",
                code(file, model.model_id),
                target,
                MONGOOSE_DEFAULT_RULE if how == "default" else MONGOOSE_COLLECTION_RULE,
                extra,
            )
        mongoose_counts = {"linked": 0, "unresolved_model": 0}
        repository_counts = {"linked": 0, "unresolved_model": 0}
        has_models = any(found.models for found in mongoose_files.values())
        for file, found in sorted(mongoose_files.items()):
            for use in found.uses if has_models else ():
                key = mongoose_model(use)
                if use.target[0] in ("field", "typed"):
                    if isinstance(key, tuple):
                        key = [(key, use.reads, use.writes)]
                    if not isinstance(key, list):
                        if key not in ("package", "field"):
                            repository_counts[key] = repository_counts.get(key, 0) + 1
                        continue
                    linked = False
                    for model_key, reads, writes in key:
                        target = mongoose_targets.get(model_key)
                        if target is None:
                            continue
                        linked = True
                        model = mongoose_files[model_key[0]].models[model_key[1]]
                        extra = {
                            "model": model.name,
                            "line": use.line,
                            "column": use.column,
                        }
                        if use.target[0] == "typed":
                            extra["method"] = use.target[2]
                        for kind, used in (("READS", reads), ("WRITES", writes)):
                            if used:
                                link(
                                    kind,
                                    code(use.file, use.caller_id),
                                    target,
                                    MONGOOSE_REPOSITORY_RULE,
                                    extra,
                                )
                    repository_counts["linked" if linked else "unresolved_model"] += 1
                    continue
                if not isinstance(key, tuple):
                    if key != "package":
                        mongoose_counts[key] = mongoose_counts.get(key, 0) + 1
                    continue
                target = mongoose_targets.get(key)
                if target is None:
                    mongoose_counts["unresolved_model"] += 1
                    continue
                mongoose_counts["linked"] += 1
                model = mongoose_files[key[0]].models[key[1]]
                source = code(use.file, use.caller_id)
                for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                    if used:
                        link(
                            kind,
                            source,
                            target,
                            MONGOOSE_CALL_RULE,
                            {
                                "model": model.name,
                                "line": use.line,
                                "column": use.column,
                            },
                        )
        # MongoDB driver collections opened by name.
        mongodb_counts = {"linked": 0}

        for file, content, tree in script_trees:
            for use in extract_mongodb_collections(
                tree,
                content,
                file,
                result.definitions,
                project=enclosing(mongodb_packages, file) is not None,
            ):
                mongodb_counts["linked"] += 1
                target = table(use.file, table_key(use.collection))
                source = code(use.file, use.caller_id)
                for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                    if used:
                        link(
                            kind,
                            source,
                            target,
                            MONGODB_COLLECTION_RULE,
                            {
                                "collection": use.collection,
                                "line": use.line,
                                "column": use.column,
                            },
                        )
        # Objection models: classes mapping to a table, whose query()
        # starts a Knex query on it.
        objection_models, objection_visible, objection_relations = _objection_models(
            result,
            [
                c
                for file, content, tree in script_trees
                for c in extract_objection_classes(
                    tree, content, file, result.definitions
                )
            ],
        )
        for model in objection_models.values():
            link(
                "MAPS_TO",
                code(model.file, model.class_id),
                table(
                    model.file,
                    table_key(
                        _knex_mapped(
                            model.table, knex_mappers.get(package_of(model.file))
                        )
                    ),
                ),
                OBJECTION_MODEL_RULE,
                {"model": model.name, "line": model.line, "column": model.column},
            )
        # Knex query builder.
        knex_counts = {
            "queries": 0,
            "created": 0,
            "columns_read": 0,
            "objection_models": len(objection_models),
            "objection_queries": 0,
        }
        knex_packages = dependents(KNEX_MODULES)
        for file, content, tree in script_trees:
            for use in extract_knex(
                tree,
                content,
                file,
                result.definitions,
                project=enclosing(knex_packages, file) is not None,
                constants=knex_constants.get(file),
                mapper=knex_mappers.get(package_of(file)),
                models=objection_visible.get(file),
                relations=objection_relations,
            ):
                target = table(use.file, table_key(use.table))
                extra = {"line": use.line, "column": use.column}
                if use.declares:
                    knex_counts["created"] += 1
                    if (use.file, use.table.lower()) in knex_schema_files:
                        continue  # Declared with its columns by the replay.
                    link(
                        "DECLARES",
                        code(use.file, None),
                        target,
                        KNEX_CREATE_RULE,
                        extra,
                    )
                    continue
                knex_counts["queries"] += 1
                rule = KNEX_QUERY_RULE
                if use.objection:
                    knex_counts["objection_queries"] += 1
                    rule = OBJECTION_QUERY_RULE
                source = code(use.file, use.caller_id)
                for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                    if used:
                        link(kind, source, target, rule, extra)
                for text in use.texts:
                    # The columns its clauses name, read as the SQL it builds.
                    statement = statement_tables(text)
                    if (
                        statement.reader == "sqlglot" or statement.prefixed_text
                    ) and statement_column_links(
                        use.file,
                        prefixed_columns(use.file, statement),
                        source,
                        rule,
                        extra,
                    ):
                        knex_counts["columns_read"] += 1
        # MikroORM entities, their columns, and EntityManager and
        # repository calls on them.
        mikro_counts = {
            "entities": 0,
            "linked": 0,
            "not_an_entity": 0,
            "columns_read": 0,
            "columns": 0,
            "columns_declared": 0,
            "not_a_table_column": 0,
        }
        mikro_packages = dependents(MIKRO_ORM_PACKAGES)
        mongo_packages = dependents((MIKRO_ORM_MONGO,))
        mikro_classes, mikro_accesses = [], []
        for file, content, tree in script_trees:
            found = extract_mikro_orm(
                tree,
                content,
                file,
                result.definitions,
                project=enclosing(mikro_packages, file) is not None,
            )
            mikro_classes.extend(found[0])
            mikro_accesses.extend(found[1])
        mikro_named = defaultdict(list)
        for c in mikro_classes:
            mikro_named[c.name].append(c)
        mikro_entities = {}
        for c in mikro_classes:
            if not c.entity or len(mikro_named[c.name]) != 1:
                continue
            mongo = enclosing(mongo_packages, c.file) is not None
            name = c.table or mikro_orm_table_name(c.name, mongo)
            target = table(c.file, name)
            mikro_counts["entities"] += 1
            link(
                "MAPS_TO",
                code(c.file, c.class_id),
                target,
                MIKRO_ORM_TABLE_RULE if c.table else MIKRO_ORM_DEFAULT_RULE,
                {"entity": c.name, "line": c.line, "column": c.column},
            )
            lineage, current = [], c
            while current is not None and len(lineage) < 8 and current not in lineage:
                lineage.append(current)
                bases = mikro_named.get(current.base or "", [])
                current = bases[0] if len(bases) == 1 else None
            columns = {}
            for owner in reversed(lineage):
                for prop, field_name, join in owner.columns:
                    column = field_name or mikro_orm_column_name(prop, mongo, join)
                    found = column_for(
                        target,
                        column,
                        owner.file,
                        MIKRO_ORM_COLUMN_RULE,
                        mikro_counts,
                        prop,
                        owner.line,
                    )
                    if found is not None:
                        columns[prop] = found
            mikro_entities[c.name] = (target, columns)
        for access in mikro_accesses:
            name = access.entity
            if isinstance(name, tuple):
                held = mikro_named.get(name[1], [])
                name = held[0].repository_of if len(held) == 1 else None
            model = mikro_entities.get(name) if name else None
            if model is None:
                mikro_counts["not_an_entity"] += 1
                continue
            mikro_counts["linked"] += 1
            target, columns = model
            source = code(access.file, access.caller_id)
            extra = {"entity": name, "line": access.line, "column": access.column}
            for kind, used in (("READS", access.reads), ("WRITES", access.writes)):
                if used:
                    link(kind, source, target, MIKRO_ORM_CALL_RULE, extra)
            for prop, sets in access.keys:
                column = columns.get(prop)
                if column is None:
                    continue
                mikro_counts["columns_read"] += 1
                link(
                    "WRITES_COLUMN" if sets else "READS_COLUMN",
                    source,
                    column,
                    MIKRO_ORM_CALL_RULE,
                    {**extra, "property": prop},
                    labels=("DbColumn", "Contract"),
                )
        # Kysely: table methods whose receiver a SCIP index resolves to
        # Kysely's own, or, in files no index covers, files importing kysely.
        kysely_counts = {
            "calls_scip": 0,
            "not_kysely": 0,
            "no_scip_index": 0,
            "columns_read": 0,
        }
        kysely_unindexed = set()
        partly_parsed = []
        for coverage in partial_scripts:
            if not references.covers(coverage.file):
                continue
            try:
                content = (root / coverage.file).read_bytes()
            except OSError:
                continue
            if sha256(content).hexdigest() != coverage.digest:
                continue
            grammar, content = script_source(coverage.file, content)
            suffix = ".tsx" if grammar == ".tsx" else ""
            if (coverage.language, suffix) not in parsers:
                parsers[coverage.language, suffix] = make_parser(
                    coverage.language, suffix
                )
            partly_parsed.append(
                (
                    coverage.file,
                    content,
                    parse_source(
                        parsers[coverage.language, suffix],
                        coverage.language,
                        suffix,
                        content,
                    ),
                )
            )
        for file, content, tree in [*script_trees, *partly_parsed]:
            calls = extract_kysely(
                tree,
                content,
                file,
                result.definitions,
                kysely_mappers.get(package_of(file)),
            )
            if calls and not references.covers(file):
                # The compiler decides what a call is; without its index the
                # calls are not read, and the run says so.
                if imports_kysely(content):
                    kysely_counts["no_scip_index"] += len(calls)
                    kysely_unindexed.add(file)
                continue
            for call in calls:
                found = references.symbols(file, call.line, call.column)
                if not any(
                    s.startswith(f"scip-typescript npm {KYSELY_MODULE} ")
                    and s.endswith(f"#{call.method}().")
                    for s in found
                ):
                    kysely_counts["not_kysely"] += 1
                    continue
                kysely_counts["calls_scip"] += 1
                tool, receipt = references.tool(file)
                rule = KYSELY_SCIP_RULE
                extra = {"indexer": tool, "receipt": receipt}
                reads, writes = KYSELY_METHODS[call.method]
                source = code(file, call.caller_id)
                position = {"line": call.line, "column": call.column, **extra}
                for name in call.tables:
                    target = table(file, table_key(name))
                    for kind, used in (("READS", reads), ("WRITES", writes)):
                        if used:
                            link(kind, source, target, rule, position)
                if call.text:
                    # The columns its clauses name, read as the SQL it builds.
                    statement = statement_tables(call.text)
                    if statement.reader == "sqlglot" and statement_column_links(
                        file, statement, source, rule, position
                    ):
                        kysely_counts["columns_read"] += 1
        # Doctrine ORM: entities, repositories and EntityManager calls.
        doctrine_classes, doctrine_uses, doctrine_renames = [], [], False
        php_texts = []
        for file, content, tree in php_trees:
            found = extract_php_doctrine(tree, content, file, result.definitions)
            doctrine_classes.extend(found[0])
            doctrine_uses.extend(found[1])
            doctrine_renames = doctrine_renames or found[2]
            if b"NamingStrategy" in content:
                php_texts.append(content.decode("utf-8", "replace"))
        doctrine_classes.extend(doctrine_mapped)

        def doctrine_source(c):
            if c.class_id is None and c.file.endswith(".xml"):
                return ["File"], f"{repo_url}::{c.file}::file"
            return code(c.file, c.class_id)

        configured, doctrine_majors = set(), set()
        if doctrine_classes:
            for suffix in (".yaml", ".yml"):
                for path in _sql_files(root, include, exclude, suffix):
                    if "doctrine" not in path.rpartition("/")[2]:
                        continue
                    content = (root / path).read_bytes()
                    services = re.findall(
                        rb"naming_strategy\s*:\s*['\"]?([\w.\\]+)", content
                    )
                    if services:
                        digests[path] = sha256(content).hexdigest()
                        configured.update(s.decode() for s in services)
            for path in _sql_files(root, include, exclude, "composer.lock"):
                content = (root / path).read_bytes()
                try:
                    locked = json.loads(content).get("packages") or []
                except (ValueError, AttributeError):
                    continue
                for package in locked:
                    if (
                        isinstance(package, dict)
                        and package.get("name") == "doctrine/orm"
                    ):
                        major = re.match(r"v?(\d+)", str(package.get("version", "")))
                        if major:
                            digests[path] = sha256(content).hexdigest()
                            doctrine_majors.add(int(major.group(1)))
            if not doctrine_majors:
                for path in _sql_files(root, include, exclude, "composer.json"):
                    content = (root / path).read_bytes()
                    try:
                        manifest = json.loads(content)
                    except ValueError:
                        continue
                    spec = (
                        (manifest.get("require") or {}).get("doctrine/orm")
                        if isinstance(manifest, dict)
                        else None
                    )
                    if isinstance(spec, str):
                        digests[path] = sha256(content).hexdigest()
                        numbers = re.findall(r"(?:^|[\s|^~>=<v])(\d+)", spec)
                        doctrine_majors.update(int(n) for n in numbers)
        doctrine_tables, doctrine_unresolved, doctrine_repositories = resolve_doctrine(
            doctrine_classes,
            doctrine_strategies(configured, php_texts, doctrine_majors),
            doctrine_renames,
        )
        for path, (mapped, name, how) in sorted(doctrine_tables.items()):
            link(
                "MAPS_TO",
                doctrine_source(mapped),
                table(mapped.file, name),
                DOCTRINE_TABLE_RULE if how == "explicit" else DOCTRINE_DEFAULT_RULE,
                {"entity": path, "line": mapped.line, "column": mapped.column},
            )
        if not doctrine_renames:
            for c in doctrine_classes:
                for name, line in c.join_tables:
                    link(
                        "MAPS_TO",
                        doctrine_source(c),
                        table(c.file, table_key(name)),
                        DOCTRINE_TABLE_RULE,
                        {"entity": c.path, "join_table": True, "line": line},
                    )
        declared_methods = {c.path: set(c.methods) for c in doctrine_classes}
        bundles = {}
        for c in doctrine_classes:
            short = c.path.rpartition("\\")[2]
            if short.endswith("Bundle") and c.class_id is not None:
                bundles.setdefault(short, set()).add(c.path.rpartition("\\")[0])

        def dql_entity(written):
            """The entity a DQL name means: itself, or a Bundle:Entity alias."""
            bundle, colon, name = written.partition(":")
            if not colon:
                return written
            namespaces = bundles.get(bundle, set())
            return (
                f"{next(iter(namespaces))}\\Entity\\{name}"
                if len(namespaces) == 1
                else None
            )

        doctrine_counts = {"linked": 0, "not_an_entity": 0, "unresolved_entity": 0}
        for use in doctrine_uses:
            if (
                use.repository is not None
                and use.repository not in doctrine_repositories
                and not use.repository.endswith("Repository")
            ):
                continue  # a finder-named method of another class
            if use.finder in declared_methods.get(use.repository, ()):
                continue  # the repository's own method, read where it is defined
            entity = use.entity or doctrine_repositories.get(use.repository)
            if use.how == "dql":
                entity = dql_entity(entity)
            mapped = doctrine_tables.get(entity)
            if mapped is None:
                reason = (
                    "unresolved_entity"
                    if entity in doctrine_unresolved
                    else "not_an_entity"
                )
                doctrine_counts[reason] += 1
                continue
            doctrine_counts["linked"] += 1
            source = code(use.file, use.caller_id)
            target = table(mapped[0].file, mapped[1])
            for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                if used:
                    link(
                        kind,
                        source,
                        target,
                        DOCTRINE_DQL_RULE if use.how == "dql" else DOCTRINE_CALL_RULE,
                        {"entity": entity, "line": use.line, "column": use.column},
                    )
        # Laravel: migrations, Eloquent models and their calls.
        php_classes, php_accesses = [], []
        for file, found in php_found:
            php_classes.extend(found[0])
            php_accesses.extend(found[1])
            for name, line in found[2]:
                link(
                    "DECLARES",
                    code(file, None),
                    table(file, name),
                    LARAVEL_MIGRATION_RULE,
                    {"line": line},
                )
        eloquent_tables, eloquent_unresolved = resolve_eloquent(php_classes)
        php_by_path = {c.path: c for c in php_classes}
        eloquent_targets = {}
        for path, (name, how) in eloquent_tables.items():
            model = php_by_path[path]
            target = table(model.file, name)
            eloquent_targets[path] = target
            if model.class_id is not None:
                link(
                    "MAPS_TO",
                    symbol(model.class_id),
                    target,
                    ELOQUENT_TABLE_RULE if how == "explicit" else ELOQUENT_DEFAULT_RULE,
                    {"line": model.line, "column": model.column},
                )
        eloquent_counts = {"linked": 0, "not_a_model": 0, "not_fixed": 0}
        for use in php_accesses:
            if use.model is None:
                if use.table == PLACEHOLDER:
                    eloquent_counts["not_fixed"] += 1
                    continue
                target, rule, extra = table(use.file, use.table), LARAVEL_DB_RULE, {}
            elif use.model in eloquent_targets:
                target, rule = eloquent_targets[use.model], ELOQUENT_CALL_RULE
                extra = {"model": use.model}
            else:
                eloquent_counts["not_a_model"] += 1
                continue
            eloquent_counts["linked"] += 1
            source = code(use.file, use.caller_id)
            for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                if used:
                    link(
                        kind,
                        source,
                        target,
                        rule,
                        {**extra, "line": use.line, "column": use.column},
                    )
        # Drizzle tables and the query-builder calls that name them.
        drizzle_tables, drizzle_uses, script_modules = {}, [], {}
        for file, content, tree in script_trees:
            found = extract_drizzle(tree, content, file, result.definitions)
            for item in found[0]:
                drizzle_tables.setdefault(file, {}).setdefault(
                    item.variable, []
                ).append(item)
            drizzle_uses.extend(found[1])
            script_modules[file] = found[2]
        by_variable = {}
        drizzle_counts = {"tables": 0, "not_fixed": 0}
        for file in sorted(drizzle_tables):
            for variable, items in sorted(drizzle_tables[file].items()):
                for item in items:
                    if item.table == PLACEHOLDER:
                        drizzle_counts["not_fixed"] += 1
                        continue
                    drizzle_counts["tables"] += 1
                    target = table(file, item.table)
                    link(
                        "DECLARES",
                        code(file, None),
                        target,
                        DRIZZLE_TABLE_RULE,
                        {
                            "line": item.line,
                            "column": item.column,
                            "variable": variable,
                        },
                    )
                if len(items) == 1 and items[0].table != PLACEHOLDER:
                    by_variable.setdefault(variable, set()).add(
                        (scope(file), table(file, items[0].table))
                    )

        def exported_table(file, name, seen=()):
            """The tables a module exports under a name, following
            re-exports and ``export *``; "?" when the chain reaches a module
            the reader cannot see (a package, or a file it could not
            parse)."""
            if file is None:
                return {"?"}
            if (file, name) in seen:
                return set()
            seen = (*seen, (file, name))
            items = drizzle_tables.get(file, {}).get(name)
            if items:
                return (
                    {table(file, items[0].table)}
                    if len(items) == 1 and items[0].table != PLACEHOLDER
                    else {None}
                )
            module = script_modules.get(file)
            if module is None:
                return {"?"}
            if name in module.re_exports:
                source, original = module.re_exports[name]
                return exported_table(resolve_import(file, source), original, seen)
            found = set()
            for source in module.star_exports:
                found |= exported_table(resolve_import(file, source), name, seen)
            return found - {"?"} if found - {"?"} else found

        # In files a scip-typescript index covers, a use is read through the
        # index: its method must resolve to drizzle-orm and its table name to
        # a table variable's definition. The name rule below runs only where
        # the index records no symbol, or only a local one, at the method
        # (it could not type the call: drizzle_scip index_unresolved).
        table_at = {
            (item.file, item.line, item.column): table(file, item.table)
            for file, variables in drizzle_tables.items()
            for items in variables.values()
            for item in items
            if item.table != PLACEHOLDER
        }
        # The column each property of a table's columns object maps to, by
        # where its key is written, and each table's columns by key.
        keys_at = {}
        drizzle_columns = Counter()
        parsed_scripts = {file: (content, tree) for file, content, tree in script_trees}

        def helper_name(file, callee):
            """The name a helper builder function gives its column, where
            the index resolves the call to its declaration."""
            names = set()
            for site_file, line, column in (
                references.definition_sites(file, *callee) or ()
            ):
                if site_file in parsed_scripts:
                    content, tree = parsed_scripts[site_file]
                    names.add(drizzle_helper_name(tree, content, line, column))
            return next(iter(names)) if len(names) == 1 else None

        # (file, line, column) of a column key -> {table: column}: a key
        # of a shared object spread into several tables maps one column of
        # each.
        shared = defaultdict(dict)

        def spread_columns(file, spreads):
            """(columns as (file, key, written, line, column, callee),
            complete) of the objects ``spreads`` name, through the index."""
            found, complete, pending, seen = (
                [],
                True,
                [(file, s) for s in spreads],
                set(),
            )
            while pending:
                at_file, (line, column) = pending.pop()
                sites = references.definition_sites(at_file, line, column) or ()
                read = False
                for site in sites:
                    if site in seen or site[0] not in parsed_scripts:
                        continue
                    seen.add(site)
                    content, tree = parsed_scripts[site[0]]
                    columns, whole, more = drizzle_spread_columns(
                        tree, content, site[1], site[2]
                    )
                    if not columns and not more:
                        continue
                    read = True
                    complete = complete and whole
                    found.extend((site[0], *c) for c in columns)
                    pending.extend((site[0], m) for m in more)
                complete = complete and read
            return found, complete

        for file, variables in drizzle_tables.items():
            for items in variables.values():
                for item in items:
                    if item.table == PLACEHOLDER:
                        continue
                    owner = table(file, item.table)
                    known = table_columns.get(owner)
                    spread, spread_whole = spread_columns(file, item.spreads)
                    entries = [(file, *c) for c in item.columns] + spread
                    if item.spreads:
                        drizzle_columns["spread_columns"] += len(spread)
                    by_key = {}
                    for at, key, written, line, column, callee in entries:
                        if written is None and callee is not None:
                            written = helper_name(at, callee)
                            if written is not None:
                                drizzle_columns["helper_names"] += 1
                        name = written if written is not None else key
                        if known is None:
                            drizzle_columns["table_columns_unknown"] += 1
                            continue
                        if name not in known:
                            # Named another way (a casing option, a
                            # column the migrations do not create).
                            drizzle_columns["not_a_table_column"] += 1
                            continue
                        drizzle_columns["columns"] += 1
                        target = f"{owner}::column::{name}"
                        shared[(at, line, column)][owner] = target
                        by_key[key] = target
                    keys_at[(item.file, item.line, item.column)] = (
                        by_key,
                        item.columns_complete
                        and spread_whole
                        and known is not None
                        and len(by_key) == len(entries),
                    )
        column_at = dict(shared)
        drizzle_scip = {
            "linked": 0,
            "no_scip_index": 0,
            "index_unresolved": 0,
            "not_drizzle": 0,
            "not_a_table": 0,
        }
        by_name_rule = []
        for use in drizzle_uses:
            called = references.symbols(use.file, use.line, use.column)
            if called is None:
                drizzle_scip["no_scip_index"] += 1
                by_name_rule.append(use)
                continue
            if all(c.startswith("local ") for c in called):
                drizzle_scip["index_unresolved"] += 1
                by_name_rule.append(use)
                continue
            if not any(" npm drizzle-orm " in c for c in called):
                drizzle_scip["not_drizzle"] += 1
                continue
            sites = references.definition_sites(use.file, use.ref_line, use.ref_column)
            targets = {table_at[s] for s in sites if s in table_at}
            if len(targets) != 1:
                drizzle_scip["not_a_table"] += 1
                continue
            drizzle_scip["linked"] += 1
            tool, receipt = references.tool(use.file)
            site = next((s for s in sites if s in table_at), None)
            by_key, whole = keys_at.get(site, ({}, False))
            place = {"line": use.line, "column": use.column}
            resolved = whole and use.keys_complete
            for key, line, column in use.keys:
                target = by_key.get(key)
                if target is None:
                    resolved = False
                    drizzle_columns["key_not_a_column"] += 1
                    continue
                drizzle_columns["keys"] += 1
                link(
                    "WRITES_COLUMN" if use.writes else "READS_COLUMN",
                    code(use.file, use.caller_id),
                    target,
                    DRIZZLE_COLUMN_KEY_RULE,
                    {"key": key, "line": line, "column": column},
                    labels=("DbColumn", "Contract"),
                )
            for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                if used:
                    link(
                        kind,
                        code(use.file, use.caller_id),
                        next(iter(targets)),
                        DRIZZLE_SCIP_RULE,
                        {
                            "variable": use.ref.name,
                            **place,
                            "indexer": tool,
                            "receipt": receipt,
                            **({"columns_resolved": True} if resolved else {}),
                        },
                    )
        # Reads of a column property, wherever the index resolves one: the
        # table's own property (users.email) or a selected row's.
        unattributed = set()

        def receiver_table(file, line, column):
            """The table whose variable the object of the property access at
            (line, column) of ``file`` resolves to, or None."""
            if file not in parsed_scripts:
                return None
            _, tree = parsed_scripts[file]
            node = tree.root_node.descendant_for_point_range(
                (line - 1, column), (line - 1, column)
            )
            access = node.parent if node is not None else None
            if access is None or access.type != "member_expression":
                return None
            target = access.child_by_field_name("object")
            if target is None or target.type not in ("identifier", "member_expression"):
                return None
            if target.type == "member_expression":
                target = target.child_by_field_name("property")
            sites = (
                references.definition_sites(
                    file, target.start_point.row + 1, target.start_point.column
                )
                or ()
            )
            owners_found = {table_at[s] for s in sites if s in table_at}
            return next(iter(owners_found)) if len(owners_found) == 1 else None

        owners = defaultdict(list)
        for d in result.definitions:
            owners[d.file].append(d)
        read_at = set()
        if column_at:
            for file, line, column, site in references.references_to(column_at):
                read_at.add((file, line, column))
                holders = column_at[site]
                if len(holders) == 1:
                    target = next(iter(holders.values()))
                else:
                    # A key shared by several tables' columns: the table is
                    # the receiver's (``agentCronJobs.updatedAt``).
                    target = holders.get(receiver_table(file, line, column))
                if target is None:
                    # A row's shared property: its table is not known, so
                    # the column's readers are not all known either.
                    drizzle_columns["reads_unattributed"] += 1
                    for unknown in holders.values():
                        unattributed.add(unknown)
                    continue
                drizzle_columns["reads"] += 1
                tool, receipt = references.tool(file)
                link(
                    "READS_COLUMN",
                    code(file, _owner_at(owners[file], file, line, column)),
                    target,
                    DRIZZLE_COLUMN_READ_RULE,
                    {
                        "line": line,
                        "column": column,
                        "indexer": tool,
                        "receipt": receipt,
                    },
                    labels=("DbColumn", "Contract"),
                )
        # A table the type checker cannot type (one whose columns point at
        # itself is typed ``any`` without an annotation): the index resolves
        # its variable but none of its properties, so ``threads.topicId``
        # reads no column above. Where the object of a property access
        # resolves to a table variable and the property itself resolves to
        # nothing, the property is that table's column of that key.
        table_names = {
            name
            for variables in drizzle_tables.values()
            for name, items in variables.items()
            if any(i.table != PLACEHOLDER for i in items)
        }
        for file, (_, tree) in parsed_scripts.items() if table_names else ():
            pending_nodes = [tree.root_node]
            while pending_nodes:
                walked = pending_nodes.pop()
                pending_nodes.extend(walked.children)
                if walked.type != "member_expression":
                    continue
                holder = walked.child_by_field_name("object")
                accessed = walked.child_by_field_name("property")
                if (
                    holder is None
                    or accessed is None
                    or holder.type != "identifier"
                    or holder.text.decode(errors="replace") not in table_names
                ):
                    continue
                line, column = accessed.start_point.row + 1, accessed.start_point.column
                if (file, line, column) in read_at:
                    continue
                if references.definition_sites(file, line, column):
                    continue
                holder_sites = (
                    references.definition_sites(
                        file, holder.start_point.row + 1, holder.start_point.column
                    )
                    or ()
                )
                on_table = [s for s in holder_sites if s in table_at]
                if len({table_at[s] for s in on_table}) != 1:
                    continue
                by_key, _ = keys_at.get(on_table[0], ({}, False))
                column_read = by_key.get(accessed.text.decode(errors="replace"))
                if column_read is None:
                    continue
                drizzle_columns["untyped_table_reads"] += 1
                tool, receipt = references.tool(file)
                link(
                    "READS_COLUMN",
                    code(file, _owner_at(owners[file], file, line, column)),
                    column_read,
                    DRIZZLE_UNTYPED_READ_RULE,
                    {
                        "line": line,
                        "column": column,
                        "indexer": tool,
                        "receipt": receipt,
                    },
                    labels=("DbColumn", "Contract"),
                )
        for name in unattributed:
            if name in column_nodes:
                column_nodes[name].properties["reads_unattributed"] = True
        drizzle_access = {"linked": 0, "not_a_table": 0}
        for use in by_name_rule:
            ref = use.ref
            if ref.how == "local":
                targets = exported_table(use.file, ref.name)
            elif ref.how == "import":
                targets = exported_table(resolve_import(use.file, ref.module), ref.name)
            else:
                targets = {"?"}
            if targets == {"?"}:
                # A package, or a module chain the reader cannot see through
                # (a file it could not parse): the one table variable of
                # that name.
                targets = _nearest(by_variable.get(ref.name, set()), scope(use.file))
            if len(targets) != 1 or None in targets:
                drizzle_access["not_a_table"] += 1
                continue
            drizzle_access["linked"] += 1
            source = code(use.file, use.caller_id)
            for kind, used in (("READS", use.reads), ("WRITES", use.writes)):
                if used:
                    link(
                        kind,
                        source,
                        next(iter(targets)),
                        DRIZZLE_QUERY_RULE,
                        {"variable": ref.name, "line": use.line, "column": use.column},
                    )
        # Rails: db/schema.rb tables, ActiveRecord models and their calls.
        ruby_classes, ruby_prefixes, ruby_accesses = [], {}, []
        rails_overridden = False
        inflections = RAILS_ENGLISH.copy()
        for file, content, tree in ruby_trees:
            found = extract_ruby_models(tree, content, file, result.definitions)
            ruby_classes.extend(found[0])
            ruby_prefixes.update(found[1])
            ruby_accesses.extend(found[2])
            for name, line in found[3]:
                link(
                    "DECLARES",
                    code(file, None),
                    table(file, name),
                    RAILS_SCHEMA_RULE,
                    {"line": line},
                )
            if file.startswith("config/") or "/config/" in file:
                if RAILS_NAMING_CONFIG.search(content) or not (
                    apply_rails_inflections(tree, content, inflections)
                ):
                    rails_overridden = True
        rails_tables, rails_unresolved = resolve_active_record(
            ruby_classes, ruby_prefixes, rails_overridden, inflections
        )
        ruby_by_path = {}
        for c in ruby_classes:
            ruby_by_path.setdefault(c.path, []).append(c)
        rails_targets = {}
        for path, (name, how) in rails_tables.items():
            model = next(
                (c for c in ruby_by_path[path] if c.superclass), ruby_by_path[path][0]
            )
            target = table(model.file, name)
            rails_targets[path] = target
            if model.class_id is not None:
                link(
                    "MAPS_TO",
                    symbol(model.class_id),
                    target,
                    RAILS_TABLE_RULE if how == "explicit" else RAILS_DEFAULT_RULE,
                    {"line": model.line, "column": model.column},
                )
        ruby_names = ruby_namespaces(ruby_by_path)
        rails_counts = {"linked": 0, "not_a_model": 0}
        for access in ruby_accesses:
            path = resolve_ruby_constant(
                access.constant, access.nesting, ruby_by_path, ruby_names
            )
            if path not in rails_targets:
                rails_counts["not_a_model"] += 1
                continue
            rails_counts["linked"] += 1
            source = code(access.file, access.caller_id)
            for kind, used in (("READS", access.reads), ("WRITES", access.writes)):
                if used:
                    link(
                        kind,
                        source,
                        rails_targets[path],
                        RAILS_ACCESS_RULE,
                        {
                            "model": path,
                            "line": access.line,
                            "column": access.column,
                        },
                    )
        files.extend(file_nodes[f] for f in sorted(file_nodes))
        # A name after an unknown prefix is the table of that name the
        # repository declares (its schema, migrations or models) in the
        # scope; with none it is left unlinked rather than made a table.
        declaring = {
            rel.target_match["qualified_name"]
            for rel in relationships
            if rel.type in ("DECLARES", "MAPS_TO")
        }
        for kind, source, (_, where, name), rule, extra, labels in prefixed_links:
            key = (where, name)
            if key in tables and tables[key].properties["qualified_name"] in declaring:
                prefixed_counts["resolved"] += 1
                link(
                    kind,
                    source,
                    tables[key].properties["qualified_name"],
                    rule,
                    {**extra, "table_prefix_unknown": True},
                    labels,
                )
            else:
                prefixed_counts["undeclared"] += 1
        merged_tables, merged_unresolved = _merge_nested_tables(
            tables,
            column_nodes,
            relationships,
            {c.manifest for c in packages},
            repo_url,
        )
        shared_nodes, shared_links = _possibly_shared_tables(
            tables, relationships, {c.manifest for c in packages}, repo_url
        )
        relationships.extend(shared_links)
        # A table the repository's own schema, migrations or models declare
        # (DECLARES, MAPS_TO) is declared; one only its SQL names is not (it
        # comes from another system's schema, or is made at run time).
        declared = {
            rel.target_match["qualified_name"]
            for rel in relationships
            if rel.type in ("DECLARES", "MAPS_TO")
        }
        for node in tables.values():
            node.properties["declared"] = node.properties["qualified_name"] in declared
        nodes = (
            [
                NodeData(
                    ["Repository"],
                    {
                        "qualified_name": repository_name,
                        "repo_url": repo_url,
                        "name": repo_url,
                        "url": repo_url,
                    },
                )
            ]
            + files
            + sorted(symbols.values(), key=lambda n: n.properties["qualified_name"])
            + sorted(
                [*tables.values(), *shared_nodes, *catalogs.values()],
                key=lambda n: n.properties["qualified_name"],
            )
            + [column_nodes[name] for name in sorted(column_nodes)]
        )
        status = (
            "partial"
            if kysely_unindexed
            or gorm_naming_unread
            or typeorm_naming_unread
            or django_unread
            or django_unindexed
            or prisma_read.unread
            or result.status != "succeeded"
            else "succeeded"
        )
        # A schema file no reader takes is a parse gap like a syntax error
        # outside the focus languages: named, but the run stays complete.
        warnings = [
            f"sql_file_unread: {path}: not UTF-8 text, or no sqlglot dialect "
            "tokenizes it"
            for path in unreadable
        ]
        warnings += [
            f"gorm_naming_unread: {module}: {reason}, so its models without a "
            "TableName method get no table"
            for module, reason in sorted(gorm_naming_unread.items())
        ]
        warnings += [
            f"typeorm_naming_unread: {path}: {reason}, so its @Entity classes "
            "without a name get no table"
            for path, reason in sorted(typeorm_naming_unread.items())
        ]
        if django_unread:
            warnings.append(
                f"django_naming_unread: {django_unread}, so Django model fields "
                "get no columns"
            )
        warnings += [
            f"foreign_key_not_parsed: {path}:{line}: no sqlglot dialect parses "
            "this statement, so its foreign keys are not read"
            for path, line in sorted(foreign_keys_unparsed)
        ]
        warnings += [
            f"drizzle_snapshot_unread: {reason}, so the foreign keys of each "
            "migration are read instead, including keys later migrations drop"
            for reason in drizzle_unread
        ]
        warnings += [
            f"prisma_schema_unread: {path}: {reason}"
            for path, reason in sorted(prisma_read.unread.items())
        ]
        if kysely_unindexed:
            warnings.append(
                f"no_scip_index: {len(kysely_unindexed)} files importing kysely "
                "have no scip-typescript index, so their Kysely queries are not "
                "read; run deepthought index-scip and pass the index"
            )
        if django_unindexed:
            warnings.append(
                f"no_scip_index: {len(django_unindexed)} files calling Django "
                "managers have no scip-python index, so their queries are not "
                "read; run deepthought index-scip and pass the index"
            )
        # A limit stops the source walk: the files after it are unread, so
        # the tables and edges reported are a lower bound.
        limits = sorted({d.code for d in result.diagnostics if d.code in SOURCE_LIMITS})
        warnings += [
            f"{code}: analysis stopped before reading every source file, "
            "so tables, models and calls in the unread files are missing"
            + (f" (max_files={self.max_files})" if code == "file_count_limit" else "")
            for code in limits
        ]
        # What made the source analysis partial, by file.
        warnings += [
            grammar_gaps.diagnostic_text(d)
            for d in result.diagnostics
            if d.code not in SOURCE_LIMITS
        ]
        warnings += [grammar_gaps.diagnostic_text(gap) for gap in gaps]
        identity = {
            "analyzer": "data-contracts",
            "analyzer_version": __version__,
            "java_snapshot": result.snapshot_id,
            "sql": sorted(digests.items()),
            "manifests": scan.manifests,
            "status": status,
        }
        snapshot_id = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return StandardizedOutput(
            nodes,
            relationships,
            ToolExecutionMetadata(
                tool_name="data-contracts",
                tool_version=__version__,
                execution_time_seconds=time.monotonic() - started,
                languages_processed=["java"] + (["sql"] if digests else []),
                files_processed=len(result.coverage) + len(digests),
                warnings=warnings,
                custom_metrics={
                    "snapshot_id": snapshot_id,
                    "analysis_status": status,
                    "source_limits": limits,
                    "model_tokens": 0,
                    "capabilities": ["data-contracts"],
                    "tables": len(tables),
                    "tables_resolved_to_enclosing_declaration": merged_tables,
                    "tables_merged_without_declaration": merged_unresolved,
                    "tables_possibly_shared": len(shared_nodes),
                    "ddl_statements": len(ddl_read),
                    # Table names written after a configured prefix: those
                    # a declared table resolves, and those none does.
                    "prefixed_tables_resolved": prefixed_counts["resolved"],
                    "prefixed_tables_undeclared": prefixed_counts["undeclared"],
                    "prefixed_statements_columns_read": prefixed_counts["columns_read"],
                    "ddl_tables_dropped": tables_dropped,
                    "ddl_tables_renamed": tables_renamed,
                    "ddl_columns": sum(
                        len(d.columns) for d in set(ddl) if d.columns_read
                    ),
                    "ddl_tables_columns_unknown": sum(
                        1 for d in set(ddl) if not d.columns_read
                    ),
                    "ddl_alter_unparsed": len(columns_unparsed),
                    "ddl_readers": dict(Counter(d.reader for d in set(ddl))),
                    "entities": len(entities),
                    "association_tables": sum(1 for m in mappings if m.member),
                    "repositories": len(repositories),
                    "repository_resolution": counts,
                    "django_models": len(model_tables),
                    "django_library_bases": library_counts,
                    "django_access_resolution": django_counts,
                    "sqlalchemy_mappings": len(sa_mappings),
                    "sqlalchemy_tables": len(sa_tables),
                    "builder_columns": dict(builder_counts),
                    "sqlalchemy_access_resolution": sa_counts,
                    "sqlalchemy_columns": dict(sa_columns_counts),
                    "gorm_columns": dict(gorm_columns_counts),
                    "sql_text": sql_counts,
                    "row_mappings": dict(scan_counts),
                    "sql_text_anywhere": text_counts,
                    "sql_columns": dict(column_counts),
                    "mybatis_mapper_statements": mybatis_counts,
                    "entity_manager_resolution": entity_counts,
                    "go_type_facts": {
                        "modules": dict(Counter(facts.modules.values())),
                        "toolchains": dict(Counter(facts.toolchains.values())),
                        "downloads": dict(
                            Counter(
                                s.partition(":")[0] for s in facts.downloads.values()
                            )
                        ),
                        "files_checked": len(facts.checked) - len(facts.partial),
                        "files_partly_checked": len(facts.partial),
                        "files_not_checked": dict(Counter(facts.uncovered.values())),
                        "calls": len(facts.calls),
                        "table_names": len(facts.table_names),
                        **(
                            {"gopath_packages": gofacts.gopath_report(facts)}
                            if facts.gopath
                            else {}
                        ),
                    },
                    "gorm_table_names": gorm_counts,
                    "gorm_default_table_names": gorm_defaults,
                    "gorm_naming_unread": len(gorm_naming_unread),
                    "gorm_access_resolution": gorm_access,
                    "xorm_access_resolution": xorm_access,
                    "sqlc_models": sqlc_counts,
                    "prisma_models": len(prisma),
                    "foreign_keys": {
                        "sql": len(set(foreign_keys)),
                        "prisma": sum(len(m.foreign_keys) for m in prisma),
                        "code": len(set(code_keys)),
                        "sql_not_parsed": len(foreign_keys_unparsed),
                        "sql_dropped": foreign_keys_dropped,
                        "sql_drops_naming_no_key": len(foreign_key_drops_unmatched),
                        "sql_rollback_files": len(rollbacks),
                        "drizzle_snapshot": len(set(drizzle_keys)),
                        "drizzle_snapshot_unread": len(drizzle_unread),
                        "prisma_migration_files_superseded": foreign_keys_superseded[
                            "prisma"
                        ],
                    },
                    "prisma_schema": {
                        "engines": dict(sorted(prisma_read.engines.items())),
                        "unread": len(prisma_read.unread),
                    },
                    "typeorm_entities": len(typeorm_mappings),
                    "typeorm_naming_unread": len(typeorm_naming_unread),
                    "typeorm_child_entities": typeorm_child_counts,
                    "name_texts": typeorm_named_counts,
                    "mongodb_collections": mongodb_counts,
                    "document_collections": dict(document_counts),
                    "knex": knex_counts,
                    "tortoise": tortoise_counts,
                    "peewee": peewee_counts,
                    "bun": bun_counts,
                    "beego": beego_counts,
                    "ent": ent_counts,
                    "mikro_orm": mikro_counts,
                    "kysely": kysely_counts,
                    "orm_access_resolution": orm_counts,
                    "typeorm_scip": typeorm_scip_counts,
                    "typeorm_columns": dict(typeorm_columns),
                    **(
                        {"typeorm_naming_strategy_unread": naming_strategy_unread}
                        if naming_strategy_unread
                        else {}
                    ),
                    "django_columns": dict(django_columns_counts),
                    "sequelize_models": len(sequelize_tables),
                    "sequelize_unresolved": len(sequelize_unresolved),
                    "sequelize_access_resolution": sequelize_counts,
                    "doctrine_entities": len(doctrine_tables),
                    "doctrine_unresolved": dict(
                        sorted(Counter(doctrine_unresolved.values()).items())
                    ),
                    "doctrine_access_resolution": doctrine_counts,
                    "mongoose_models": len(mongoose_tables),
                    "mongoose_unresolved": dict(
                        sorted(Counter(mongoose_unresolved.values()).items())
                    ),
                    "mongoose_access_resolution": dict(sorted(mongoose_counts.items())),
                    "mongoose_repository_resolution": dict(
                        sorted(repository_counts.items())
                    ),
                    "eloquent_models": len(eloquent_tables),
                    "eloquent_unresolved": len(eloquent_unresolved),
                    "eloquent_access_resolution": eloquent_counts,
                    "drizzle_tables": drizzle_counts,
                    "drizzle_access_resolution": drizzle_access,
                    "drizzle_scip": drizzle_scip,
                    "drizzle_columns": dict(drizzle_columns),
                    "prisma_columns": dict(prisma_counts),
                    "active_record_models": len(rails_tables),
                    "active_record_unresolved": len(rails_unresolved),
                    "active_record_access_resolution": rails_counts,
                    "scope": "tables from CREATE TABLE, Prisma schemas, "
                    "Rails schema files, Laravel and Sequelize migrations and "
                    "JPA, Django, SQLAlchemy, GORM, TypeORM, Sequelize, "
                    "Eloquent, Doctrine, ActiveRecord and Mongoose mappings, read and "
                    "written by "
                    "repositories, ORM calls and the SQL text code runs; per "
                    "datasource URL, Compose database or nearest package",
                },
            ),
        )

    async def get_symbol_definitions(self):
        return {}


def _script_module_constants(result, script_trees):
    """{file: {name: text}}: the module-level string constants each script
    file declares, and those it imports by name (``import { T } from``)
    from the one project module that declares them."""
    declared = {
        file: script_string_constants(tree.root_node, content)
        for file, content, tree in script_trees
    }
    found = {file: dict(values) for file, values in declared.items() if values}
    stars = _script_star_exports(script_trees)

    def exported(file, seen=()):
        """A module's constants with those of the modules it re-exports
        whole (``export * from "./m"``)."""
        values = dict(declared.get(file, {}))
        for target in stars.get(file, ()):
            if target not in seen and len(seen) < 8:
                for key, text in exported(target, (*seen, file)).items():
                    values.setdefault(key, text)
        return values

    for (file, local), entries in name_bindings(result).names.items():
        if file not in declared or local in declared[file] or len(entries) != 1:
            continue
        name, targets = entries[0]
        if name is None or len(targets) != 1:
            continue
        source = exported(targets[0])
        text = source.get(name)
        if text is not None:
            found.setdefault(file, {})[local] = text
        # An imported enum brings its string members.
        for key, text in source.items():
            if key.startswith(name + "."):
                found.setdefault(file, {})[local + key[len(name) :]] = text
    return found


def _objection_models(result, classes):
    """(models, visible): the objection models among ``classes``
    (ObjectionClass) as {(file, name): class}, and {file: {local: (table,
    id column)}} of the models each file's names stand for: its own, and
    those it imports from the project module declaring them. A class is a
    model when it sets tableName and its bases lead to objection's Model
    through classes of the project."""
    by_file = defaultdict(dict)
    for c in classes:
        by_file[c.file][c.name] = c
    bindings = name_bindings(result).names

    def imported(file, local):
        """The class a file's imported name stands for, or None."""
        entries = bindings.get((file, local), ())
        if len(entries) != 1:
            return None
        name, targets = entries[0]
        if len(targets) != 1:
            return None
        declared = by_file.get(targets[0], {})
        if name in (None, "default"):
            exported = [c for c in declared.values() if c.exported_default]
            return exported[0] if len(exported) == 1 else None
        return declared.get(name)

    def relative(c):
        """The class a base imported by a relative path names, when the
        imports resolved leave it out (a whole-module require)."""
        module, name = c.base
        if not module.startswith("."):
            return None
        path = posixpath.normpath(posixpath.join(posixpath.dirname(c.file), module))
        stem = re.sub(r"\.(?:js|mjs|cjs|jsx|ts|tsx)$", "", path)
        for candidate in (
            path,
            *(stem + ext for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")),
            *(f"{path}/index{ext}" for ext in (".ts", ".js")),
        ):
            declared = by_file.get(candidate)
            if not declared:
                continue
            if name in ("default", "*"):
                exported = [d for d in declared.values() if d.exported_default]
                return exported[0] if len(exported) == 1 else None
            return declared.get(name)
        return None

    def is_model(c, seen=()):
        if c.base == ("objection", "Model"):
            return True
        if c in seen or len(seen) > 8:
            return False
        base = resolved_bases.get((c.file, c.name))
        return base is not None and is_model(base, (*seen, c))

    resolved_bases = {}
    for c in classes:
        module, name = c.base
        if module is None:
            base = by_file[c.file].get(name)
        elif c.base_local is not None:
            base = imported(c.file, c.base_local) or relative(c)
        else:
            base = None
        if base is not None:
            resolved_bases[c.file, c.name] = base
    models = {(c.file, c.name): c for c in classes if c.table and is_model(c)}
    visible = defaultdict(dict)
    for c in models.values():
        visible[c.file][c.name] = (c.table, c.id_column, (c.file, c.name))
    for file, local in bindings:
        c = imported(file, local)
        if c is not None and (c.file, c.name) in models:
            visible[file].setdefault(local, (c.table, c.id_column, (c.file, c.name)))
    # Each model's relations: the related model (its modelClass, a name
    # the model's file binds) and table (that model's, else join.to's),
    # and the join table of a many-to-many relation.
    tables = defaultdict(set)
    for key, c in models.items():
        tables[c.table].add(key)
    relations = {}
    for key, c in models.items():
        found = {}
        for name, written, to_table, through in c.relations:
            target = visible.get(c.file, {}).get(written) if written else None
            if target is not None:
                found[name] = (target[2], target[0], through)
            elif to_table:
                # The model whose table join.to names, when one does.
                owners = tables.get(to_table, set())
                found[name] = (
                    next(iter(owners)) if len(owners) == 1 else None,
                    to_table,
                    through,
                )
        relations[key] = found
    return models, dict(visible), relations


def _script_star_exports(script_trees):
    """{file: [file]}: the project modules each script module re-exports
    whole with ``export * from "./relative"``."""
    files = {file for file, _, _ in script_trees}
    found = {}
    for file, content, tree in script_trees:
        if b"export *" not in content:
            continue
        for node in tree.root_node.named_children:
            if node.type != "export_statement" or node.child_by_field_name(
                "declaration"
            ):
                continue
            if any(
                c.type in ("export_clause", "namespace_export")
                for c in node.named_children
            ):
                continue
            source = node.child_by_field_name("source")
            spec = (
                content[source.start_byte + 1 : source.end_byte - 1].decode(
                    "utf-8", "replace"
                )
                if source is not None
                else ""
            )
            if not spec.startswith("."):
                continue
            base = posixpath.normpath(posixpath.join(posixpath.dirname(file), spec))
            stem = re.sub(r"\.(?:js|mjs|cjs|jsx)$", "", base)
            for candidate in (
                base,
                *(stem + ext for ext in (".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs")),
                *(f"{base}/index{ext}" for ext in (".ts", ".tsx", ".js", ".jsx")),
            ):
                if candidate in files:
                    found.setdefault(file, []).append(candidate)
                    break
    return found


def _library_model_bases(root, models, references):
    """``models`` with ``django_base`` set on each whose written base the
    SCIP index resolves to a class of an installed distribution that is a
    Django model (``frameworks.django.data_contracts.library_models``), and
    the counts: bases read, models found, releases unread."""
    from dataclasses import replace

    from deepthought.analysis.adapters.frameworks.django.data_contracts import (
        library_class,
        library_models,
    )
    from ..scip.indexers import DEFAULT_PROJECT_NAME

    declared = {m.name for m in models}
    wanted = {}
    for model in models:
        if model.django_base or any(b in declared for b in model.bases):
            continue
        for line, column in model.base_at:
            if references.definition_places(model.file, line, column):
                continue  # a class the project declares
            found = library_class(references.symbols(model.file, line, column))
            if found is not None and found[0] != DEFAULT_PROJECT_NAME:
                # (The index names the analyzed project itself so.)
                wanted.setdefault(model.model_id, set()).add(found)
    counts = {"bases": sum(len(v) for v in wanted.values())}
    if not wanted:
        return models, counts
    found, unread = library_models(root, set().union(*wanted.values()))
    counts["models"] = len(found)
    counts["unread_releases"] = sorted(unread)
    return [
        replace(m, django_base=True) if wanted.get(m.model_id, set()) & found else m
        for m in models
    ], counts


def _name_text_families(script_trees, go_trees):
    """The name-text Families (this tool's and the plugins',
    ``contributions.NAME_TEXT_FAMILIES``) whose library some source file
    can use, by its markers."""
    from .contributions import name_text_families

    contents = [content for _, content, _ in [*script_trees, *go_trees]]
    return tuple(
        family
        for family in (*NAME_TEXT_FAMILIES, *name_text_families())
        if any(marker in content for marker in family.markers for content in contents)
    )


def _name_texts(result, references, script_trees, go_trees, families):
    """(typeorm classes, typeorm texts, table texts, counts) of the names of
    stored data the code gives as text
    (``deepthought.analysis.tools.data_contracts.name_texts``):

    - ``{entity class id: (entity name, file, line, column)}``: classes a
      call names both as its one type argument and, as text, as the entity
      TypeORM looks up by name (``getRepository<E>(id, 'e')``); a class
      named by two texts gets none;
    - TypeORM texts without a type argument, and xorm and GORM table names
      (``Table("t")``), as NameTexts."""
    from .tables import typeorm_target_parameters, typeorm_type_argument
    from .name_texts import name_texts

    trees = {}
    for file, content, tree in script_trees:
        trees[file] = ("typescript", content, tree)
    for file, content, tree in go_trees:
        trees[file] = ("go", content, tree)
    definitions = {d.id: d for d in result.definitions}
    declared = {}
    typeorm = any(family.name == "typeorm" for family in families)
    for file, content, tree in script_trees:
        if not typeorm or b"EntityTarget" not in content:
            continue
        for owner, positions in typeorm_target_parameters(
            tree, content, file, result.definitions
        ).items():
            d = definitions[owner]
            declared.setdefault((d.file, d.symbol), {}).setdefault(
                "typeorm", set()
            ).update(positions)
    texts, counts = name_texts(result, references, trees, families, declared)
    by_file = defaultdict(list)
    for d in result.definitions:
        if d.kind == "Class":
            by_file[d.file].append(d)

    def class_at(file, line, column):
        best = None
        for d in by_file.get(file, ()):
            if (d.line, d.column) <= (line, column) <= (d.end_line, d.end_column):
                size = (d.end_line - d.line, d.end_column - d.column)
                if best is None or size < best[0]:
                    best = (size, d)
        return None if best is None else best[1]

    named, typeorm_texts, table_texts = defaultdict(set), [], []
    for text in texts:
        if text.family != "typeorm":
            table_texts.append(text)
            continue
        written = typeorm_type_argument(text.node)
        if written is None:
            typeorm_texts.append(text)
            continue
        if written is False:
            continue  # several type arguments, or one that names no class
        line, column = written.start_point.row + 1, written.start_point.column
        classes = {
            d.id
            for place in references.definition_places(text.file, line, column) or ()
            if (d := class_at(*place)) is not None
        }
        if len(classes) != 1:
            continue
        named[next(iter(classes))].add((text.text, text.file, line, column))
    found = {}
    counts["named_twice"] = 0
    for entity, uses in named.items():
        if len({name for name, *_ in uses}) != 1:
            counts["named_twice"] += 1
            continue
        found[entity] = min(uses)
    counts["classes"] = len(found)
    return found, typeorm_texts, table_texts, counts


def _typeorm_chain(language, content, call, file=None, resolve=None):
    """What the code does with the repository a TypeORM name lookup
    returns: the method chained on it (``getRepository('e').find()``), else
    the methods later called on the one variable it is assigned to
    (``const repo = await getRepository('e'); repo.find()``). Empty when
    the repository is used any other way (returned, passed on, stored)."""
    from .tables import _chained_method

    method = _chained_method(call, content)
    methods = [method] if method is not None else _script_held_methods(call)
    found = set()
    for method in methods or ():
        found |= {"READS"} if method not in _TYPEORM_WRITES else set()
        found |= {"WRITES"} if method not in _TYPEORM_READS else set()
    return tuple(sorted(found))


_SCRIPT_FUNCTIONS = (
    "function_declaration",
    "function_expression",
    "function",
    "arrow_function",
    "method_definition",
    "generator_function_declaration",
)


def _script_held_methods(call):
    """The methods called on the one variable a TypeScript or JavaScript
    call's result (through ``await``) is assigned to, later in the same
    function: None when there is no such variable or it is used another
    way than calling a method on it."""
    node = call
    while node.parent is not None and node.parent.type in (
        "await_expression",
        "parenthesized_expression",
    ):
        node = node.parent
    holder = node.parent
    if holder is None:
        return None
    if (
        holder.type == "variable_declarator"
        and holder.child_by_field_name("value") == node
    ):
        name = holder.child_by_field_name("name")
    elif (
        holder.type == "assignment_expression"
        and holder.child_by_field_name("right") == node
    ):
        name = holder.child_by_field_name("left")
    else:
        return None
    if name is None or name.type != "identifier":
        return None
    body = holder
    while body is not None and body.type not in _SCRIPT_FUNCTIONS:
        body = body.parent
    if body is None:
        return None
    methods, pending = [], [body]
    while pending:
        current = pending.pop()
        pending.extend(current.named_children)
        if (
            current.type != "identifier"
            or current.text != name.text
            or current.start_byte <= name.end_byte
        ):
            continue
        up = current.parent
        if (
            up is not None
            and up.type == "assignment_expression"
            and up.child_by_field_name("left") == current
        ):
            continue  # repo = other: reassigned, not used
        outer = up.parent if up is not None else None
        if (
            up is not None
            and up.type == "member_expression"
            and up.child_by_field_name("object") == current
            and outer is not None
            and outer.type == "call_expression"
            and outer.child_by_field_name("function") == up
        ):
            property_ = up.child_by_field_name("property")
            methods.append(property_.text.decode("utf-8", "replace"))
            continue
        return None
    return methods


_GO_FUNCTIONS = ("function_declaration", "method_declaration", "func_literal")


def _go_parameter_names(function):
    """The parameter names of a Go function node, in order (receiver
    left out)."""
    parameters = function.child_by_field_name("parameters")
    names = []
    for declaration in parameters.named_children if parameters else ():
        if declaration.type not in (
            "parameter_declaration",
            "variadic_parameter_declaration",
        ):
            continue
        found = [c for c in declaration.children_by_field_name("name")]
        names.extend(found or [None])
    return [n.text if n is not None else None for n in names]


def _go_chain(reads, writes, depth=3):
    """What the code does with the result of a Go library call: the
    methods chained on it, else those called later on the one variable it
    is assigned to, followed into the project's functions it is passed to
    (``resolve``) up to ``depth`` calls deep. Empty when the use is not
    known (returned, stored, passed to a function no index resolves)."""

    def walk(node):
        found = set()
        while (
            node.parent is not None
            and node.parent.type == "selector_expression"
            and node.parent.child_by_field_name("operand") == node
            and node.parent.parent is not None
            and node.parent.parent.type == "call_expression"
        ):
            field = node.parent.child_by_field_name("field")
            method = field.text.decode("utf-8", "replace") if field else ""
            found |= {"READS"} if method in reads else set()
            found |= {"WRITES"} if method in writes else set()
            node = node.parent.parent
        return found, node

    def uses(file, body, name, after, resolve, level):
        """The kinds of the calls on variable ``name`` in ``body`` after
        byte ``after``, or None when it is used another way."""
        found, pending = set(), [body]
        while pending:
            current = pending.pop()
            pending.extend(current.named_children)
            if (
                current.type != "identifier"
                or current.text != name
                or current.start_byte <= after
            ):
                continue
            up = current.parent
            if up is not None and up.type == "expression_list":
                around = up.parent
                if (
                    around is not None
                    and around.type == "assignment_statement"
                    and around.child_by_field_name("left") == up
                ):
                    continue  # sess = sess.Where(...): reassigned, not used
            if (
                up is not None
                and up.type == "selector_expression"
                and up.child_by_field_name("operand") == current
            ):
                found |= walk(current)[0]
                continue
            if (
                up is not None
                and up.type == "argument_list"
                and up.parent is not None
                and up.parent.type == "call_expression"
                and resolve is not None
                and level < depth
            ):
                passed = passed_to(file, up.parent, current, resolve, level)
                if passed is None:
                    return None
                found |= passed
                continue
            return None
        return found

    def passed_to(file, call, argument, resolve, level):
        """What the project's function called by ``call`` does with
        ``argument``: None when it is not resolved or uses it another
        way."""
        position = [c for c in call.child_by_field_name("arguments").named_children]
        if argument not in position:
            return None
        position = position.index(argument)
        function = call.child_by_field_name("function")
        if function is not None and function.type == "selector_expression":
            function = function.child_by_field_name("field")
        if function is None:
            return None
        definitions = resolve(file, function)
        if not definitions:
            return None
        found = set()
        for target_file, definition in definitions:
            names = _go_parameter_names(definition)
            if position >= len(names) or names[position] is None:
                return None
            body = definition.child_by_field_name("body")
            if body is None:
                return None
            more = uses(
                target_file, body, names[position], body.start_byte, resolve, level + 1
            )
            if more is None:
                return None
            found |= more
        return found

    def held(file, node, resolve):
        """What later calls on the one variable ``node`` is assigned to
        do (sess := x.Table("t"); sess.Count()), or None when the variable
        is used any other way or there is none."""
        parent = node.parent
        if parent is not None and parent.type == "expression_statement":
            # sess.Select("id").Table("t") on its own: the chain changes
            # the variable it starts from, whose later calls decide.
            root = node
            while root is not None and root.type in (
                "call_expression",
                "selector_expression",
            ):
                root = root.child_by_field_name(
                    "function" if root.type == "call_expression" else "operand"
                )
            body = parent
            while body is not None and body.type not in _GO_FUNCTIONS:
                body = body.parent
            if root is None or root.type != "identifier" or body is None:
                return None
            return uses(file, body, root.text, node.end_byte, resolve, 0)
        if parent is None or parent.type != "expression_list":
            return None
        statement = parent.parent
        if statement is None or statement.type not in (
            "short_var_declaration",
            "assignment_statement",
            "var_spec",
        ):
            return None
        left = statement.child_by_field_name("left") or statement.child_by_field_name(
            "name"
        )
        if left is not None and left.type == "expression_list":
            names = list(left.named_children)
        else:
            names = [left] if left is not None else []
        if len(names) != 1 or names[0].type != "identifier":
            return None
        body = statement
        while body is not None and body.type not in _GO_FUNCTIONS:
            body = body.parent
        if body is None:
            return None
        return uses(file, body, names[0].text, names[0].start_byte, resolve, 0)

    def chain(language, content, call, file=None, resolve=None):
        found, top = walk(call)
        if not found:
            found = held(file, top, resolve) or set()
        return tuple(sorted(found))

    return chain


def _symbol_positions(pattern, positions):
    def match(symbols):
        return positions if any(pattern.fullmatch(s) for s in symbols) else ()

    return match


# Library inputs that take the name of stored data as text
# (deepthought.analysis.tools.data_contracts.name_texts): TypeORM's
# getRepository (and tree and mongo forms) first argument; xorm's and GORM's
# Table first argument, with what the chain after each does to the named data.
NAME_TEXT_FAMILIES = (
    name_texts_family(
        "typeorm",
        _symbol_positions(TYPEORM_TARGET_SYMBOL, {0}),
        _typeorm_chain,
        markers=(b"typeorm",),
    ),
    name_texts_family(
        "xorm",
        _symbol_positions(
            re.compile(
                r"scip-go gomod (?:xorm\.io/xorm|github\.com/go-xorm/xorm) \S+ "
                r".*[#/]Table\(\)\."
            ),
            {0},
        ),
        _go_chain(XORM_READS, XORM_WRITES),
        markers=(b"xorm",),
    ),
    name_texts_family(
        "gorm",
        _symbol_positions(
            re.compile(
                r"scip-go gomod (?:gorm\.io/gorm|github\.com/jinzhu/gorm) \S+ "
                r".*[#/]Table\(\)\."
            ),
            {0},
        ),
        _go_chain(
            GORM_CHAIN_READS | GORM_READ_WRITES, GORM_CHAIN_WRITES | GORM_READ_WRITES
        ),
        markers=(b"gorm",),
    ),
)


def _checked_receivers(root, result, references, calls):
    """``receiver_entities(call)`` for the TypeORM readers: the parsed
    classes the TypeScript checker gives as the type arguments of the
    receiver of each call the index resolves to a TypeORM repository
    method (``Repository<E>``). The checker runs once, on those calls."""
    from .tables import TYPEORM_METHOD_SYMBOL, _TYPEORM_BUILDER_START
    from ..scip.calls import _Lines, _to_index
    from deepthought.analysis.adapters.languages.typescript.receivers import (
        checked_calls,
    )

    lines = _Lines(Path(root))
    wanted, methods = {}, {}
    for call in calls:
        called = references.symbols(call.file, call.line, call.column)
        if not called or not any(
            (
                m := TYPEORM_METHOD_SYMBOL.fullmatch(c)
                or _TYPEORM_BUILDER_START.fullmatch(c)
            )
            and m.group(1) in ("Repository", "TreeRepository", "MongoRepository")
            for c in called
        ):
            continue
        text = lines.get(call.file, call.line)
        wanted[(call.file, call.line, _to_index(text, call.column, "utf-16"))] = (
            call.file,
            call.line,
            call.column,
        )
        methods[(call.file, call.line, call.column)] = call.method
    classes = defaultdict(list)
    for d in result.definitions:
        if d.kind == "Class":
            classes[d.file].append(d)
    found, generic, bound = defaultdict(set), defaultdict(set), {}

    def declared_at(site):
        around = [
            d for d in classes.get(site.file, ()) if d.line <= site.line <= d.end_line
        ]
        return max(around, key=lambda d: (d.line, d.column)) if around else None

    def bind(prepared, facts):
        # The generic classes whose lookups a type parameter types, with
        # what each looks up, and the classes binding those parameters.
        lookups = defaultdict(set)
        for fact in facts:
            key = wanted.get((fact.file, fact.line, fact.character))
            method = methods.get(key)
            if method is None or method == "createQueryBuilder":
                continue  # A builder's reads and writes are its chain's.
            kind = "WRITES" if method in _TYPEORM_WRITES else "READS"
            for site, index in fact.receiver_parameters:
                if (owner := declared_at(site)) is not None and index >= 0:
                    lookups[owner].add((index, kind, method))
        bound.update(_generic_bindings(prepared, result, lookups))

    facts, packages = _receiver_facts(root, wanted, checked_calls, bind)
    for fact in facts:
        key = wanted.get((fact.file, fact.line, fact.character))
        if key is None:
            continue
        for site in fact.receiver:
            if (entity := declared_at(site)) is not None:
                found[key].add(entity)
        for site, index in fact.receiver_parameters:
            if (owner := declared_at(site)) is not None and index >= 0:
                generic[key].add((owner, index))

    def receiver_entities(call):
        return tuple(found.get((call.file, call.line, call.column), ()))

    def receiver_parameters(call):
        """(generic class, position) of each of its type parameters the
        call's receiver is typed by (``Repository<T>`` in ``Store<T>``)."""
        return tuple(sorted(generic.get((call.file, call.line, call.column), ())))

    receiver_entities.packages = packages
    receiver_entities.parameters = receiver_parameters
    receiver_entities.bindings = bound
    return receiver_entities


def _generic_bindings(root, result, lookups):
    """{(class, entity class): {(generic class, kind, method)}} for the
    generic classes of ``lookups`` ({generic class: {(position, kind,
    method)}}: TypeORM calls on a repository typed by one of its type
    parameters): each workspace class that binds such a parameter to a
    class, by extending the generic class directly or through generic
    bases (``class Users extends Store<User>``), as the TypeScript checker
    resolves it. ``root`` is the workspace or its prepared copy, whose
    paths are the workspace's."""
    from ..scip.calls import _Lines, _to_index
    from deepthought.analysis.adapters.languages.typescript.receivers import (
        class_bindings,
    )

    if not lookups:
        return {}
    lines = _Lines(Path(root))

    def name_at(d):
        text = lines.get(d.file, d.line)
        name = d.symbol.rsplit(".", 1)[-1].encode()
        at = text.find(name, d.column)
        if at < 0:
            return None
        return (d.file, d.line, _to_index(text, at, "utf-16"))

    classes = defaultdict(list)
    by_name = {}
    for d in result.definitions:
        if d.kind == "Class":
            classes[d.file].append(d)
            at = name_at(d)
            if at is not None:
                by_name[at] = d
    extending = {s.owner_id for s in result.supertypes if s.kind == "extends"}
    asked = [at for at, d in by_name.items() if d.id in extending]
    owners = [at for at, d in by_name.items() if d in lookups]
    with_owner = {(at[0], at[1]): by_name[at] for at in owners}

    def declared_at(site):
        around = [
            d for d in classes.get(site.file, ()) if d.line <= site.line <= d.end_line
        ]
        return max(around, key=lambda d: (d.line, d.column)) if around else None

    found = defaultdict(set)
    for binding in class_bindings(root, asked, owners):
        bound = by_name.get((binding.file, binding.line, binding.character))
        owner = with_owner.get((binding.owner.file, binding.owner.line))
        if bound is None or owner is None:
            continue
        for index, kind, method in lookups[owner]:
            if index >= len(binding.arguments):
                continue
            for site in binding.arguments[index]:
                entity = declared_at(site)
                if entity is not None:
                    found[(bound, entity)].add((owner, kind, method))
    return found


def _receiver_facts(root, wanted, checked_calls, after=None):
    """The checker's facts for ``wanted`` calls, and how the packages it types
    them with were found; ``after(prepared root, facts)`` then runs in the same
    prepared workspace. The checker types ``Repository<E>`` only with TypeORM's
    declarations in ``node_modules``: a workspace that declares packages and
    has none (a fresh checkout; the indexers install into a copy they remove)
    is copied and installed as for scip-typescript
    (``deepthought.analysis.adapters.languages.typescript.dependencies``), and
    the checker runs on the copy,
    whose paths are the workspace's."""
    from ..scip.indexers import INSTALL_TIMEOUT_FLOOR_SECONDS, install_timeout
    from deepthought.analysis.adapters.languages.typescript.dependencies import prepare
    from deepthought.common.scratch import temporary_directory

    if not wanted:
        return [], "none"
    with temporary_directory("deepthought-receivers-") as scratch:
        prepared = prepare(
            root, scratch, timeout=install_timeout(INSTALL_TIMEOUT_FLOOR_SECONDS)
        )
        facts = checked_calls(prepared["root"], wanted)
        if after is not None:
            after(prepared["root"], facts)
        return facts, prepared["status"]


def _from_tables(clause):
    """``t AS a, u AS b``: the tables of a GORM chain's FROM clause (its
    Table and Joins text) with their aliases, without the join conditions,
    so a fragment resolves its aliases and reads only its own columns;
    None when sqlglot does not read it."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    try:
        tree = sqlglot.parse_one(f"SELECT 1 FROM {clause}")
    except (SqlglotError, ValueError, RecursionError):
        return None
    tables = [
        t.name + (f" AS {t.alias}" if t.alias else "")
        for t in tree.find_all(exp.Table)
        if t.name
    ]
    return ", ".join(tables) if tables else None
