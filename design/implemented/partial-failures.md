# Answers that hide failures

Dec 22, 2026 · implemented, for 0.7.0; reviewed; what WebDAV needs besides [XML](xml.md) and other APIs need too

A `207 Multi-Status` passes the status check even if every item failed. The same happens with
bulk endpoints that answer 200 and list errors inside, such as `{"errors": true, "items": [...]}`
of Elasticsearch, the `UnprocessedItems` of DynamoDB, or `errors` of GraphQL. A stub returns such
an answer as if all had gone well, and callers forget to look.

## What the library gives

One exception, `PartialError`, and a recipe:

```python
class Search(Client):
    @POST("/_bulk")
    def _bulk(self, actions: Body[List[Action]]) -> BulkAnswer: ...

    def bulk(self, actions: List[Action]) -> BulkAnswer:
        """Run the actions.

        Raises:
            PartialError: Some failed. ``error.result`` has the whole answer.
        """
        answer = self._bulk(actions)
        failed = [item for item in answer.items if item.status >= 400]
        if failed:
            raise PartialError(answer, failed)
        return answer
```

- `PartialError(result, failures)` derives from `WirecallError`, not from `HTTPError`, because the
  status is not an error. Its text has the number of failures, not their content.
- The library never raises it.
- Code that uses several clients can catch one exception for all of them.

## What was dropped

- **A marker on the result**, `Annotated[BulkAnswer, Failures(find)]`, that raises when `find`
  returns something. The review by Terra advised against it, and it is right: the plain method above
  does the same, while the marker needed rules for `WithResponse`, `parse()`, streams and custom
  readers.
- **A type for 207**, `MultiStatus[T]`. It would have to know where each API keeps the items and
  their statuses. WebDAV has a status line per group of properties inside each item; Elasticsearch
  nests each item under the name of its action. The model that the author writes says it better.
- **An option for the generator.** Of five public definitions at hand, one mentions 207, once.
