---
license: mit
language:
- zh
- en
metrics:
- f1
base_model:
- BAAI/bge-reranker-v2-m3
tags:
- RAG
- highlight
- context-pruning
- context-engineering
- semantic-highlight
datasets:
- zilliz/msmarco-context-relevance-with-think
- zilliz/natural_questions-context-relevance-with-think
- zilliz/gooaq-context-relevance-130k-context-relevance-with-think
- zilliz/wikipedia_zh_cn_500k-context-relevance-with-think
- zilliz/mmarco_chinese_200k-context-relevance-with-think
- zilliz/dureader-context-relevance-with-think
pipeline_tag: token-classification
---
# Semantic Highlight Bilingual Model

## What is Semantic Highlight?

![Traditional Highlight vs Semantic Highlight](https://zc277584121.github.io/images/highlight-preview/traditional_vs_semantic_highlight.png)
Traditional search highlighting works by matching keywords. When you search for "iPhone performance" on an e-commerce site, only the words "iPhone" and "performance" get highlighted in the results. But what if the product description says "Powered by A15 Bionic chip, scores over 1 million in benchmarks, smooth performance with no lag"? This clearly answers the performance question, yet nothing gets highlighted because it doesn't contain the exact word "performance".

**Semantic Highlight** solves this problem by understanding meaning, not just matching words. It highlights text segments that are semantically relevant to your query, even if they don't contain the exact keywords. This is crucial in RAG (Retrieval-Augmented Generation) scenarios where users need to quickly identify relevant information in long retrieved documents.

For more technical details, check out our blog here: https://huggingface.co/blog/zilliz/zilliz-semantic-highlight-model

### Why a Lightweight Model?

Highlighting happens on every search query - it needs to be fast and cost-effective. Large language models would be too slow and expensive for this real-time task. This model is designed to be:
- **Small**: ~0.6B, deployable on standard servers
- **Fast**: Millisecond-level inference
- **Accurate**: Trained on context-relevance datasets

## Model Details

- **Base Model**: BAAI/bge-reranker-v2-m3
- **Languages**: Chinese and English
- **Task**: Context relevance prediction for semantic highlighting, almost the same as context pruning

## Quick Start

### Installation

```bash
pip install transformers torch
```

### Usage

#### English Example

```python
from transformers import AutoModel

model = AutoModel.from_pretrained(
    "zilliz/semantic-highlight-bilingual-v1",
    trust_remote_code=True
)

question = "What are the symptoms of dehydration?"
context = """
Dehydration occurs when your body loses more fluid than you take in.
Common signs include feeling thirsty and having a dry mouth.
The human body is composed of about 60% water.
Dark yellow urine and infrequent urination are warning signs.
Water is essential for many bodily functions.
Dizziness, fatigue, and headaches can indicate severe dehydration.
Drinking 8 glasses of water daily is often recommended.
"""

result = model.process(
    question=question,
    context=context,
    threshold=0.5,
    # language="en",  # Language can be auto-detected, or explicitly specified
    return_sentence_metrics=True,  # Enable sentence probabilities
)

highlighted = result["highlighted_sentences"]
print(f"Highlighted {len(highlighted)} sentences:")
for i, sent in enumerate(highlighted, 1):
    print(f"  {i}. {sent}")
print(f"\nTotal sentences in context: {len(context.strip().split('.')) - 1}")

# Print sentence probabilities if available
if "sentence_probabilities" in result:
    probs = result["sentence_probabilities"]
    print(f"\nSentence probabilities: {probs}")
```

```
Highlighted 3 sentences:
  1. Common signs include feeling thirsty and having a dry mouth.

  2. Dark yellow urine and infrequent urination are warning signs.

  3. Dizziness, fatigue, and headaches can indicate severe dehydration.


Total sentences in context: 7

Sentence probabilities: [0.01702437922358513, 0.9901671409606934, 0.002306025242432952, 0.9472107887268066, 0.0009636427275836468, 0.9724337458610535, 0.0009910146472975612]
```

## Parameters

- `question`: Query text
- `context`: Document text to highlight
- `threshold`: Relevance threshold (0-1), default 0.5. Lower values include more sentences.
- `language`: Language code ("en", "zh", or "auto"). If not specified, language will be auto-detected.
- `return_sentence_metrics`: Return per-sentence relevance scores

## Output

- `highlighted_sentences`: List of highlighted sentences (relevant sentences only)
- `compression_rate`: Percentage of text removed
- `sentence_probabilities`: Relevance score for each sentence (if `return_sentence_metrics=True`)

## How does it work?
![semantic-highlight-with-sentence-filter](https://zc277584121.github.io/images/semantic-highlight-released/semantic-highlight-with-sentence-filter.png)
The input consists of a query and a text passage, and the output is a relevance score for each token position in the text. Token scores are then aggregated into sentence scores, and a threshold is applied to highlight or remove sentences accordingly.

Specifically, the model concatenates inputs as `[BOS] + Query + Context`, scores each token in the context (between 0 and 1), averages token scores within each sentence to obtain sentence scores, and finally highlights sentences with high scores while removing those with low scores. The model essentially performs a single pass over the context, using scores to indicate which parts merit attention.