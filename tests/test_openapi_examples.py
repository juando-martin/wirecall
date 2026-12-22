# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Example responses that the generator takes from a definition."""

import importlib
import json

import pytest
from test_openapi import JSON, STR, Maker, obj, spec

from wirecall import MockResponse
from wirecall.testing import MockTransport, check_examples


@pytest.fixture
def make(tmp_path, monkeypatch):
    return Maker(tmp_path, monkeypatch)


def examples_of(maker):
    if "examples.py" not in maker.result.files:
        return None
    return importlib.import_module(f"{maker.name}.examples").EXAMPLES


def answer(status, media=JSON, schema=None, **example):
    return {
        status: {
            "description": "",
            "content": {media: {"schema": schema or {}, **example}},
        }
    }


PET = obj(["id"], id={"type": "integer"}, photoUrls={"type": "array", "items": STR})


def test_keys_follow_the_generated_paths_and_the_client_answers(make):
    api = make(
        spec(
            {
                "/pets/{petId}": {
                    "get": {
                        "tags": ["pets"],
                        "parameters": [
                            {
                                "name": "petId",
                                "in": "path",
                                "required": True,
                                "schema": STR,
                            }
                        ],
                        "responses": answer(
                            "200", schema=PET, example={"id": 1, "photoUrls": ["a"]}
                        ),
                    }
                }
            }
        )
    )
    examples = examples_of(make)
    assert examples == {"GET /pets/{pet_id}": {200: {"id": 1, "photoUrls": ["a"]}}}
    mock = MockTransport(examples=examples)
    pet = type(api)("https://test.example", transport=mock).pets.get("x")
    assert (pet.id, pet.photo_urls) == (1, ["a"])
    assert check_examples(type(api), examples) == []


def test_examples_refs_and_what_is_left_out(make):
    definition = spec(
        {
            "/a": {
                "get": {
                    "responses": {
                        **answer(
                            "200",
                            examples={
                                "one": {"$ref": "#/components/examples/One"},
                                "two": {"value": 2},
                            },
                        ),
                        **answer(
                            "201",
                            examples={
                                "far": {"externalValue": "https://x.example/e.json"}
                            },
                        ),
                        **answer("2XX", example=3),
                        **answer("default", example=4),
                        **answer(
                            "404", "application/problem+json", example={"title": "no"}
                        ),
                        **answer("409", "text/plain", example="busy"),
                        **answer("410", "application/octet-stream", example="x"),
                        **answer("422", example=None),
                    }
                }
            }
        },
    )
    definition["components"]["examples"] = {"One": {"value": {"n": 1}}}
    make(definition)
    a = examples_of(make)["GET /a"]
    assert a == {
        200: {"n": 1},
        404: MockResponse(
            404,
            json={"title": "no"},
            headers={"Content-Type": "application/problem+json"},
        ),
        409: MockResponse(409, content="busy", headers={"Content-Type": "text/plain"}),
        422: None,
    }
    notes = make.result.notes
    assert notes["example in another file (externalValue), left out"] == ["GET /a"]
    assert notes["example of a body that is neither JSON nor text, left out"] == [
        "GET /a"
    ]


def test_the_media_type_that_the_endpoint_reads(make):
    make(
        spec(
            {
                "/a": {
                    "get": {
                        "responses": {
                            "200": {
                                "description": "",
                                "content": {
                                    "text/plain": {"schema": STR, "example": "text"},
                                    JSON: {
                                        "schema": obj(x=STR),
                                        "example": {"x": "json"},
                                    },
                                },
                            }
                        }
                    }
                }
            }
        )
    )
    assert examples_of(make) == {"GET /a": {200: {"x": "json"}}}


def test_a_large_example_is_left_out(make):
    big = {"x": "a" * (64 * 1024)}
    make(spec({"/a": {"get": {"responses": answer("200", example=big)}}}))
    assert examples_of(make) is None
    assert make.result.notes["example larger than 64 KiB, left out"] == ["GET /a"]


def test_a_yaml_date_is_written_as_text(tmp_path):
    path = tmp_path / "api.yaml"
    path.write_text(
        "openapi: 3.1.0\ninfo: {title: T, version: '1'}\n"
        "servers: [{url: 'https://api.example.com'}]\n"
        "paths:\n  /a:\n    get:\n      responses:\n        '200':\n"
        "          description: ''\n          content:\n            application/json:\n"
        "              schema: {}\n"
        "              example: {when: !!timestamp 2026-12-22}\n"
    )
    from wirecall.openapi import generate

    result = generate(path, tmp_path / "dated")
    assert '"when": "2026-12-22"' in result.files["examples.py"]


def test_endpoints_with_one_key_get_no_examples(make):
    make(
        spec(
            {
                "/a": {"post": {"responses": answer("200", example={"x": 1})}},
                "/a?beta=true": {
                    "post": {"responses": answer("200", example={"x": 2})}
                },
                "/b": {"get": {"responses": answer("200", example={"y": 1})}},
            }
        )
    )
    assert examples_of(make) == {"GET /b": {200: {"y": 1}}}
    assert make.result.notes[
        "examples of endpoints with the same method and path, left out"
    ] == ["POST /a"]


def test_examples_false_and_a_stale_file(tmp_path):
    from wirecall.openapi import generate

    path, config, folder = tmp_path / "api.json", tmp_path / "c.toml", tmp_path / "out"
    path.write_text(
        json.dumps(
            spec({"/a": {"get": {"responses": answer("200", example={"x": 1})}}})
        )
    )
    config.write_text("examples = false\n")
    generate(path, folder)
    assert (folder / "examples.py").exists()
    assert generate(path, folder, config=config, check=True).obsolete == ["examples.py"]
    assert (folder / "examples.py").exists()
    generate(path, folder, config=config)
    assert not (folder / "examples.py").exists()
    assert generate(path, folder, config=config, check=True).obsolete == []


def test_the_command_says_that_examples_are_copied(tmp_path, capsys):
    from wirecall.__main__ import main

    path = tmp_path / "api.json"
    path.write_text(
        json.dumps(
            spec({"/a": {"get": {"responses": answer("200", example={"x": 1})}}})
        )
    )
    assert main(["generate", str(path), "-o", str(tmp_path / "out")]) == 0
    assert (
        "examples.py has the examples of the definition as they are"
        in capsys.readouterr().out
    )


def test_an_example_nested_too_deeply_is_left_out(make):
    deep = []
    for _ in range(210):
        deep = [deep]
    make(spec({"/a": {"get": {"responses": answer("200", example=deep)}}}))
    assert examples_of(make) is None
    assert make.result.notes["example nested too deeply, left out"] == ["GET /a"]


def test_the_mock_takes_the_examples_of_errors(make):
    make(
        spec(
            {
                "/a": {
                    "get": {
                        "responses": {
                            "404": {
                                "description": "",
                                "content": {
                                    "application/problem+json": {
                                        "schema": {"type": "object"},
                                        "example": {"title": "no"},
                                    }
                                },
                            }
                        }
                    }
                }
            }
        )
    )
    table = examples_of(make)
    mock = MockTransport(examples=table)
    assert mock.use_example("GET /a", 404) is mock
