# The embedding model

The five files here are the model Segue uses to turn a text into a vector of 384 numbers, so that
"something mellow for a Sunday morning" finds shows by what they are like. They are not Segue's own
work and are unchanged.

| | |
| --- | --- |
| Model | [BAAI/bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5), by the Beijing Academy of Artificial Intelligence ([FlagEmbedding](https://github.com/FlagOpen/FlagEmbedding)) |
| These files | [Qdrant/bge-small-en-v1.5-onnx-Q](https://huggingface.co/Qdrant/bge-small-en-v1.5-onnx-Q), Qdrant's quantized ONNX port, revision `aa8f8b060edb00e03bfdd08813a2949946c8ba55`. It is the copy that the `fastembed` package fetches under the model's name |
| Licence | MIT. Both model pages on Hugging Face say so; neither carries a licence file, so `LICENSE` here is the one from the FlagEmbedding repository |
| `model_optimized.onnx` | 66,465,124 bytes, SHA-256 `51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431` |

They are in the repository so that a fresh clone searches by meaning without fetching anything: on
4 December 2026 the download from Hugging Face stalled more often than it arrived
([docs/STACK.md](../../docs/STACK.md)). The vectors in `data/wren.rl` were made with this model, so a
question has to be embedded with the same one.

If a file is missing, `segue/embed.py` fetches the model into `data/cache/models` instead.
