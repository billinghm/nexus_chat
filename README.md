# Nexus Chat

A private chat with the language models on your own machine, through
[Ollama](https://ollama.com). Chats are saved, answers appear as they are written,
you can switch model at any point in a chat, and models that can use tools can search
the web and read pages. You can attach photos and files, keep a memory for every chat, and
change a message you sent.

Runs inside a portal at `/chat`, or on its own:

```bash
pip install -r requirements.txt
python app.py        # http://127.0.0.1:5093/chat/  (this computer only)
```

## Settings

From the environment, or a `.env` file in this folder. It's read again for every answer,
so a change needs no restart.

| Name | What | Default |
|---|---|---|
| `OLLAMA_URL` | where Ollama is | `http://127.0.0.1:11434` |
| `CHAT_MODEL` | the model a new chat starts with, until you pick another | `qwen2.5:7b-instruct` |
| `CHAT_VISION_MODEL` | looks at photos for a model that can't | the biggest one under 5.5 GB that can see |
| `CHAT_NUM_GPU` | layers to put on the graphics card; empty lets Ollama decide | `99`, all of them |
| `CHAT_CARD_GB` | the graphics card's memory | `6` |
| `OLLAMA_NUM_CTX` | how much a model can keep in mind, in tokens (environment only) | `12288` |
| `TAVILY_API_KEY` | web search by [Tavily](https://tavily.com) | |
| `OLLAMA_API_KEY` | web search by [Ollama](https://docs.ollama.com/capabilities/web-search) | |

**`CHAT_NUM_GPU`.** Ollama leaves part of a model off the card when it would only just
fit, and that is slow: a 7B model on a 6 GB card wrote 7 tokens a second that way and 55
with all of it on the card. If the card really hasn't the room, the answer is asked for
again with Ollama deciding. A model bigger than `CHAT_CARD_GB` is left to Ollama from the
start, because every failed try makes it load again.

## Models

The menu lists every model Ollama has that can chat, so `ollama pull <model>` is all it
takes to add one. Models without tools say "can't search by itself": they still get the
page if you paste a link, and only the question if you don't.

Models that can think first get a menu for how hard to try:

| | |
|---|---|
| Fast | answers straight away |
| Think | thinks first |
| Deep | thinks with about five times the room of Think: slowest |

Ollama only knows thinking on and off for most models, so the levels are how many tokens it
may think for (`THINKING` in `llm.py`). Deep also gets a longer context, which makes the
model load again when you switch to it or back. A model that thinks until its room runs out,
or stops without an answer, is asked to answer from what it had.

On 20 hard questions (logic, sums, counting, code) with a 4B model, one Deep attempt got 18
right. So did the answer most of four shorter attempts agreed on, in twice the time. Having
the model check its own answer did no better than Think.

## Photos and files

The paperclip, a drop onto the page, or a paste; up to six with a message.

**Photos.** A model that can see is given the photo itself (the latest three of a chat). For
one that can't, another model looks first, with your question in mind, and writes down what's
there; the model you picked answers from that, and can have it look again later in the chat.
That needs one that can see: `ollama pull qwen3-vl:4b`. A photo is made smaller before it's
sent (2 megapixels), which also drops where it was taken.

**Files.** PDFs, Word documents (`.docx`) and anything that is plain text, up to 25 MB. Only
the text is kept, and clicking the file shows it. All of it goes to the model if there's
room: some 5 pages, or 25 with a model under 3.6 GB, which gets a longer context for it. Of a longer
one it gets the parts that share the most words with your question, and can ask for any
other page. So a question about something in it works well, and "summarise all of this" less so.

**Text recognition.** With Tesseract installed (`sudo apt install tesseract-ocr`), scanned PDFs
can be read (the first 10 pages), and the words in a photo go along with it.

## Memory

**Memory**, below the list of chats, is what every chat is told: how to answer, or things
about you. Ask a model that can use tools to remember something and it adds it itself. It can only do
that in answer to a message of yours that says so, so no page or file can.

## Changing a message

The pencil under a message of yours. The chat goes on from the new one, and the old one is
kept with everything that came after it: the arrows go between them. Files stay attached.

## Web search

| Setting | |
|---|---|
| Auto | the model decides whether to search |
| Always | it searches before it answers, whether it wants to or not |
| Reddit | it searches Reddit before it answers |
| Off | nothing goes out |

Search needs no account: it asks [Parallel](https://parallel.ai/mcp), and if that doesn't
answer or its free limit is used up, [Exa](https://exa.ai/mcp), then Wikipedia. A Tavily or
Ollama key, if there is one, goes first. The page says who found each set of results.
The model can keep a search to one site, and does for opinions and recommendations (Reddit);
`site:example.com` in your question does it too.
Google isn't used: it doesn't allow programs to search, and sends them an empty page. A link in your message is always read first
(unless the web is off). `[1]` in an answer opens that source; numbers and lists of
sources that match nothing it was given are taken out, because small models invent them.

**What leaves the machine:** the search words the model chooses, and requests for the
pages it reads. The chat itself doesn't, and neither do photos and files. The model is told to keep
what's private out of its searches, but it does choose the words: turn the web off to be sure.

**What a web page can't do.** Its text goes to the model, so it may try to give the model
orders. It can't get far: the model can open only addresses that you wrote or that a
search returned; nothing on this machine or its network can be opened, checked on the
connection itself and after every redirect (`web.py`); and an answer is shown with no HTML
of its own and no pictures (`render.py`), on a page that may load nothing from other sites.

## How it works

| File | |
|---|---|
| `routes.py` | the page and its API |
| `worker.py` | one answer, as its own process: it goes on when the page closes or the server restarts, and Stop ends it |
| `llm.py` | Ollama: the list of models, the chat, cutting a long chat to fit |
| `reading.py` | what's in an attached file, read in a process of its own |
| `documents.py` | which parts of a long file the model gets |
| `web.py` | search, and the text of a page |
| `render.py` | Markdown to safe HTML |
| `db.py` | SQLite: `instance/chat.db` |
| `people.py` | in a portal with several accounts, a folder each |
| `ollama_queue.py` | taking turns at the model with other programs on the machine |

**Long chats.** The model sees the whole chat until it passes about 4,600 tokens (some
3,000 words). Then the older part is summarised by the model, and it goes on with the
summary and the latest messages. Nothing is deleted: the page still shows every message,
with a line where the summary takes over that opens to show it. The chat's name comes from
the model after the first answer, until you rename it.

## Tests

From the folder above this one: `python -m unittest discover -s nexus_chat/tests -t .`
The model is a stand-in and nothing goes to the internet.
