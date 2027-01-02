# Did the upload land?

[@eonist’s Blood DAV issue #197](https://github.com/blood-labs/blood-dav/issues/197)
asks for a way to lose a PUT reply after the server has saved the file.
This example adds a second failure. Agent Failure Lab stops the client worker
after it observes the closed connection, before it checkpoints the result.
A fresh worker resumes the same LangGraph thread against the running server.

## Run the check

Use a trusted source build of the [Blood DAV candidate for #197](https://github.com/Nandish3010/blood-dav/commit/a89bfb46c798830c0c7b04f4eaec8f96f94ecf20)
(`feature/197-drop-after-put`) with `--drop-after-put` in its help output.
The stock 0.7.3 release lacks that flag. Follow
[Blood DAV’s build instructions](https://github.com/blood-labs/blood-dav/blob/main/CONTRIBUTING.md#build-from-source)
in the candidate checkout to produce `build/blood-dav`.

From the Agent Failure Lab root, with the two checkouts side by side, run

```sh
uv run --locked python -m reproductions.blood_dav.check --server ../blood-dav/build/blood-dav
```

Adjust the path to your executable. The check starts a fresh loopback
server for each case with temporary storage and no inherited credentials.
It needs no running service, account or model. The first uv run may install
the Lab’s locked dependencies.

## Expected results

Each row runs twice, once in memory and once on disk. An initial PUT with
`If-Match: *` against a missing file must return 412 without consuming the
fault. The client then tries to create a 1,024-byte file with
`If-None-Match: *`.

| Case | Create replies | What the client does |
|---|---|---|
| Flag off | 201 | Checks the saved bytes and ETag without a restart |
| Read first | EOF | After restart, reads the file and skips a second PUT |
| Guarded retry | EOF, then 412 | After restart, repeats the conditional create. The existing file prevents an overwrite |

EOF means the server closed before sending any reply bytes. In the two
restart cases the parent independently observes zero files, then one after
the crash and one after recovery. It checks the original bytes and ETag.
The server’s compact log distinguishes one create attempt from two.
Every case ends with an intentional `If-Match` update that must return
204, a new ETag and the new bytes on a fresh GET.

This tests one client, one resource and a running server over plain HTTP.
The file count measures visible state. It cannot rule out additional
internal writes or establish who wrote identical bytes under concurrency.
