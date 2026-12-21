"""Objection: models map to their tables, and the queries their query()
starts read and write them as Knex queries do."""

import importlib.util
import unittest

from tests.analysis.tools.data_contracts.test_knex_columns import analyze, links

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

PACKAGE = '{"name": "app", "dependencies": {"knex": "^3.0.0", "objection": "^3"}}\n'

MIGRATION = """exports.up = async (knex) => {
  await knex.schema.createTable('people', (t) => {
    t.increments();
    t.string('name');
    t.integer('age');
  });
  await knex.schema.createTable('links', (t) => {
    t.string('hash').primary();
    t.string('target');
  });
  await knex.schema.createTable('pets', (t) => {
    t.increments();
    t.integer('ownerId');
  });
  await knex.schema.createTable('toys', (t) => {
    t.increments();
  });
  await knex.schema.createTable('pet_toys', (t) => {
    t.integer('petId');
    t.integer('toyId');
  });
};
"""

BASE = """const { Model } = require('objection');
class BaseModel extends Model {}
module.exports = BaseModel;
"""

PERSON = """const BaseModel = require('./base');
const Pet = require('./pet');
class Person extends BaseModel {
  static get tableName() {
    return 'people';
  }
  static get relationMappings() {
    return {
      pets: {
        relation: Model.HasManyRelation,
        modelClass: Pet,
        join: { from: 'people.id', to: 'pets.ownerId' },
      },
    };
  }
  static adults() {
    return this.query().select('name').where('age', '>', 17);
  }
  birthday() {
    return this.$query().patch({ age: 1 });
  }
}
module.exports = Person;
"""

PET = """const { Model } = require('objection');
class Pet extends Model {
  static tableName = 'pets';
  static relationMappings = {
    toys: {
      relation: Model.ManyToManyRelation,
      modelClass: 'Toy',
      join: {
        from: 'pets.id',
        through: { from: 'pet_toys.petId', to: 'pet_toys.toyId' },
        to: 'toys.id',
      },
    },
  };
}
module.exports = Pet;
"""

LINK = """import { Model } from 'objection';
export class Link extends Model {
  static tableName = 'links';
  static idColumn = 'hash';
}
"""

SERVICE = """import Person from './models/person';
import { Link } from './models/link';
import { ModelClass } from 'objection';
import Pet from './models/pet';

export const rename = (id: number, name: string) =>
  Person.query().patch({ name }).where('id', id);
export const remove = (id: number) => Person.query().deleteById(id);
export const resolve = (hash: string) => Link.query().findById(hash);
export const store = (person: object) => Person.query().insertGraph(person);

export const withPets = () => Person.query().withGraphFetched('[pets.toys]');
export const adopt = (id: number) =>
  Person.relatedQuery('pets').for(id).insert({});
export async function petsOf(id: number) {
  const person = await Person.query().findById(id);
  return person.$relatedQuery('pets');
}
export const toysOf = (pet: Pet) => pet.$relatedQuery('toys');
export const touch = (person: Person) => person.$query().patch({ age: 2 });

export class Links {
  constructor(private links: ModelClass<Link>) {}
  targets() {
    return this.links.query().select('target');
  }
}

class NotAModel {
  static query() { return []; }
}
export const other = () => NotAModel.query();
"""


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar not installed")
class ObjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = analyze(
            {
                "package.json": PACKAGE,
                "migrations/001.js": MIGRATION,
                "src/models/base.js": BASE,
                "src/models/person.js": PERSON,
                "src/models/link.ts": LINK,
                "src/models/pet.js": PET,
                "src/service.ts": SERVICE,
            }
        )

    def test_models_map_to_their_tables(self):
        self.assertEqual(
            links(self.output, "MAPS_TO"),
            [
                ("MAPS_TO", "Link", "links"),
                ("MAPS_TO", "Person", "people"),
                ("MAPS_TO", "Pet", "pets"),
            ],
        )

    def test_queries_read_and_write_the_model_table(self):
        found = links(self.output, "READS", "WRITES")
        for expected in (
            ("WRITES", "rename", "people"),
            ("WRITES", "remove", "people"),
            ("READS", "resolve", "links"),
            ("WRITES", "store", "people"),
            ("READS", "Person.adults", "people"),
            ("READS", "Links.targets", "links"),
        ):
            self.assertIn(expected, found)
        self.assertFalse([f for f in found if f[1] in ("other", "NotAModel.query")])
        self.assertNotIn(("READS", "rename", "people"), found)

    def test_query_clauses_name_columns(self):
        found = links(self.output, "READS_COLUMN", "WRITES_COLUMN")
        for expected in (
            ("WRITES_COLUMN", "rename", "people::column::name"),
            ("READS_COLUMN", "rename", "people::column::id"),
            ("READS_COLUMN", "remove", "people::column::id"),
            # findById compares the model's idColumn.
            ("READS_COLUMN", "resolve", "links::column::hash"),
            ("READS_COLUMN", "Person.adults", "people::column::age"),
            ("READS_COLUMN", "Links.targets", "links::column::target"),
        ):
            self.assertIn(expected, found)
        # A graph insert's columns are not fixed by the call.
        self.assertFalse([f for f in found if f[1] == "store"])

    def test_relations_and_instances_reach_their_tables(self):
        found = links(self.output, "READS", "WRITES")
        for expected in (
            # Eager loads read each relation of the expression.
            ("READS", "withPets", "pets"),
            ("READS", "withPets", "toys"),
            ("READS", "withPets", "pet_toys"),
            # A related query runs on the related table.
            ("WRITES", "adopt", "pets"),
            ("READS", "petsOf", "pets"),
            ("READS", "toysOf", "toys"),
            ("READS", "toysOf", "pet_toys"),
            # An instance's $query() runs on its model's table.
            ("WRITES", "touch", "people"),
            ("WRITES", "Person.birthday", "people"),
        ):
            self.assertIn(expected, found)
        self.assertNotIn(("WRITES", "adopt", "people"), found)
