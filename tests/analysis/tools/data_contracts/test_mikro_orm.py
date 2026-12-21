"""MikroORM: entities map to their tables and columns, and EntityManager
and repository calls read and write them."""

import importlib.util
import unittest

from tests.analysis.tools.data_contracts.test_knex_columns import analyze, links

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

PACKAGE = '{"name": "app", "dependencies": {"@mikro-orm/postgresql": "^6"}}\n'

BASE = """import { PrimaryKey, Property } from '@mikro-orm/core';
export abstract class Base {
  @PrimaryKey()
  id!: number;
  @Property()
  createdAt = new Date();
}
"""

ENTITIES = """import { Entity, ManyToOne, OneToMany, Property } from '@mikro-orm/core';
import { Base } from './base';

@Entity()
export class BookTag extends Base {
  @Property({ fieldName: 'label' })
  name!: string;
}

@Entity({ tableName: 'authors' })
export class Author extends Base {
  @Property()
  fullName!: string;
  @OneToMany(() => Book, (b) => b.author)
  books!: Book[];
}

@Entity()
export class Book extends Base {
  @Property()
  title!: string;
  @ManyToOne(() => Author)
  author!: Author;
}
"""

REPOSITORY = """import { EntityRepository } from '@mikro-orm/postgresql';
import { Author } from './entities';
export class AuthorRepository extends EntityRepository<Author> {}
"""

SERVICE = """import { EntityManager, EntityRepository } from '@mikro-orm/postgresql';
import { InjectRepository } from '@mikro-orm/nestjs';
import { Author, Book, BookTag } from './entities';
import { AuthorRepository } from './repository';

export class Library {
  constructor(
    private readonly em: EntityManager,
    @InjectRepository(Book) private readonly books: EntityRepository<Book>,
    private readonly authors: AuthorRepository,
  ) {}

  byTitle(title: string) {
    return this.books.findOne({ title });
  }
  named(fullName: string) {
    return this.authors.find({ fullName });
  }
  tags() {
    return this.em.find(BookTag, { name: 'x' });
  }
  async add(title: string) {
    const book = new Book();
    book.title = title;
    await this.em.persistAndFlush(book);
  }
  rename(id: number, title: string) {
    return this.em.nativeUpdate(Book, { id }, { title });
  }
}
"""


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar not installed")
class MikroOrmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = analyze(
            {
                "package.json": PACKAGE,
                "src/base.ts": BASE,
                "src/entities.ts": ENTITIES,
                "src/repository.ts": REPOSITORY,
                "src/service.ts": SERVICE,
            }
        )

    def test_entities_map_to_their_tables(self):
        self.assertEqual(
            links(self.output, "MAPS_TO"),
            [
                ("MAPS_TO", "Author", "authors"),
                ("MAPS_TO", "Book", "book"),
                ("MAPS_TO", "BookTag", "book_tag"),
            ],
        )

    def test_properties_declare_columns(self):
        columns = sorted(
            r.target_match["qualified_name"].split("::db-table::")[1]
            for r in self.output.relationships
            if r.type == "HAS_COLUMN"
        )
        self.assertEqual(
            columns,
            [
                "authors::column::created_at",
                "authors::column::full_name",
                "authors::column::id",
                "book::column::author_id",
                "book::column::created_at",
                "book::column::id",
                "book::column::title",
                "book_tag::column::created_at",
                "book_tag::column::id",
                "book_tag::column::label",
            ],
        )

    def test_calls_read_and_write(self):
        found = links(self.output, "READS", "WRITES")
        for expected in (
            ("READS", "Library.byTitle", "book"),
            ("READS", "Library.named", "authors"),
            ("READS", "Library.tags", "book_tag"),
            ("WRITES", "Library.add", "book"),
            ("WRITES", "Library.rename", "book"),
        ):
            self.assertIn(expected, found)

    def test_object_keys_name_columns(self):
        found = links(self.output, "READS_COLUMN", "WRITES_COLUMN")
        for expected in (
            ("READS_COLUMN", "Library.byTitle", "book::column::title"),
            ("READS_COLUMN", "Library.named", "authors::column::full_name"),
            ("READS_COLUMN", "Library.tags", "book_tag::column::label"),
            ("READS_COLUMN", "Library.rename", "book::column::id"),
            ("WRITES_COLUMN", "Library.rename", "book::column::title"),
        ):
            self.assertIn(expected, found)



# A file the TypeScript grammar cannot parse at all has an ERROR root in
# place of a program, so a typed name in it has no enclosing scope.
UNPARSED = (
    b"async function run(role: string): Promise<void> {\n"
    b"  let result: Shelf;\n"
    b"  size: number,\n"
    b'  const marker = out.indexOf("\x00END\x00");'
)


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar not installed")
class UnparsedFileTests(unittest.TestCase):
    def test_a_file_with_an_error_root_is_read_without_failing(self):
        from deepthought.analysis.tools.data_contracts.tables import (
            extract_mikro_orm,
        )
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(UNPARSED)
        self.assertEqual(tree.root_node.type, "ERROR")
        extract_mikro_orm(tree, UNPARSED, "src/bench.ts", [], project=True)
