# Jev for Flash

A [Flash](https://github.com/Natuworkguy/Flash) extension that makes
**Jev**, TypeSafe's hosted decision model, a System One model. Once it is
installed, pick it like any other:

```text
/systemone model @jev/jev
```

or from the System One model menu in the web UI. It needs no Ollama.

System One puts quick typed questions to a small model: yes or no, which
of these options, how much on a scale. With autonomous mode on, it
reviews every tool call that would otherwise have asked you first, and
the agent can ask it for a second opinion with `ask_system_one`. Jev was
made for exactly this kind of question. It answers all of them in one
request, with calibrated probabilities instead of prose.

## Install

You need a TypeSafe API key.

```text
/extension install github@Natuworkguy/flash-jev
```

Then give it the key: on Flash's Extensions page, **Settings** on jev,
then **API key**. You can also pick one of your saved secrets there.
Or set `TYPESAFE_API_KEY` in the environment Flash runs in, the same
variable TypeSafe's own SDKs read.

Check that it works:

```text
/jev
```

That says whether the key was accepted, and lists the models it can use.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| API key | `TYPESAFE_API_KEY` | Your TypeSafe key. It is kept as a secret and is never shown back. |
| Model | `jev-latest` | Which Jev answers. `jev-latest` follows each release; name a dated model from `/jev` to pin one. `TYPESAFE_DEFAULT_MODEL` counts while this is left as it is. |
| API address | `https://api.typesafe.ai` | Change it only for a gateway in front of TypeSafe. `TYPESAFE_BASE_URL` counts while this is left as it is. |

## How it answers

Flash sends the state (what you asked for, and the tool call being
reviewed) plus its questions. All of them go to `POST /v1/systemone` in
one request, and the answers come back in Flash's typed shape:

| Question | Jev's answer |
| --- | --- |
| yes/no (`noul`) | the probability of yes |
| choice | the option picked, every option's probability, and how sure it is |
| score | where on the scale, with each level's probability, a legend and how sure it is |

Flash then checks every answer against its question's type before acting
on it. An answer that is missing, of the wrong type, or offers a choice
that was never asked about is refused with the reason, never guessed at.
A review that cannot be answered does not let the call through.

When the API is busy (429 or a 5xx), the request is tried up to three
times, waiting as long as the server asks to. Wait times over 8 seconds
are not waited out. Everything finishes inside the 30 seconds Flash
gives a System One model. A rejected key, a model the key cannot use,
or an unknown model each says which one it was and what to do.

## Tests

```bash
python -m pytest tests
```

The tests run against a local stand-in for the API, so they send nothing
to TypeSafe. They need a Flash checkout, found the same way Flash runs
the extension: importable already, at `FLASH_REPO`, or beside this
folder. The last test installs the extension into a throwaway Flash home
and asks `@jev/jev` through Flash itself.
