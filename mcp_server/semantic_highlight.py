"""
Semantic Highlight Module

Uses zilliz/semantic-highlight-bilingual-v1 to identify semantically relevant 
sentences within retrieved document chunks. Enhances RAG results by highlighting
the most relevant portions of text.

The model identifies the most important sentences for a given query question.
"""

from typing import List, Dict, Optional
import re
from transformers import AutoModel
from mcp_server.logging_config import get_logger

logger = get_logger(__name__)

# Singleton to avoid reloading the model on each request
_HIGHLIGHT_MODEL = None
_HIGHLIGHT_MODEL_ERROR = None


def get_highlight_model():
    """Load and cache the semantic highlight model."""
    global _HIGHLIGHT_MODEL, _HIGHLIGHT_MODEL_ERROR
    
    if _HIGHLIGHT_MODEL_ERROR:
        raise RuntimeError(_HIGHLIGHT_MODEL_ERROR)
    
    if _HIGHLIGHT_MODEL is None:
        try:
            logger.info("Loading semantic highlight model 'zilliz/semantic-highlight-bilingual-v1'...")
            _HIGHLIGHT_MODEL = AutoModel.from_pretrained(
                "zilliz/semantic-highlight-bilingual-v1",
                trust_remote_code=True
            )
            logger.info("Semantic highlight model loaded successfully.")
        except Exception as e:
            _HIGHLIGHT_MODEL_ERROR = str(e)
            logger.error(f"Failed to load semantic highlight model: {e}")
            raise
    
    return _HIGHLIGHT_MODEL


def _split_into_sentences(text: str) -> List[str]:
    """Split text into sentences using common delimiters."""
    # Simple sentence splitting using common endings
    sentences = re.split(r'(?<=[.!?])\s+', text.strip())
    
    # Filter out empty sentences
    sentences = [s.strip() for s in sentences if s.strip()]
    
    return sentences if sentences else [text.strip()]


def highlight_context(question: str, context: str, threshold: float = 0.5) -> dict:
    """
    Identify semantically relevant sentences in context for a given question.
    
    Uses the zilliz/semantic-highlight-bilingual-v1 model to score each sentence
    and return only the most relevant ones.
    
    Args:
        question: The search query or question
        context: The document text to analyze
        threshold: Relevance threshold (0-1). Lower = more sentences highlighted
        
    Returns:
        dict with:
        - highlighted_sentences: List of relevant sentences
        - sentence_probabilities: Per-sentence relevance scores
        - compression_rate: Percentage of text removed
        - total_sentences: Total number of sentences analyzed
        - highlighted_count: Number of highlighted sentences
    """
    if not context or not question:
        return {
            "highlighted_sentences": [],
            "sentence_probabilities": [],
            "compression_rate": 0.0,
            "total_sentences": 0,
            "highlighted_count": 0
        }
    
    try:
        model = get_highlight_model()
        
        # Split into sentences
        sentences = _split_into_sentences(context)
        if not sentences:
            return {
                "highlighted_sentences": [],
                "sentence_probabilities": [],
                "compression_rate": 0.0,
                "total_sentences": 0,
                "highlighted_count": 0
            }
        
        # Process through the model
        result = model.process(
            question=question,
            context=context,
            threshold=threshold,
            return_sentence_metrics=True
        )
        
        highlighted_sentences = result.get("highlighted_sentences", [])
        sentence_probabilities = result.get("sentence_probabilities", [])
        
        # Calculate compression rate
        total_chars = len(context)
        highlighted_chars = sum(len(s) for s in highlighted_sentences)
        compression_rate = 1.0 - (highlighted_chars / total_chars if total_chars > 0 else 0.0)
        
        return {
            "highlighted_sentences": highlighted_sentences,
            "sentence_probabilities": sentence_probabilities,
            "compression_rate": compression_rate,
            "total_sentences": len(sentences),
            "highlighted_count": len(highlighted_sentences)
        }
    
    except Exception as e:
        logger.error(f"Error during semantic highlighting: {e}")
        # Return fallback: return sentences with basic scoring
        return {
            "highlighted_sentences": [],
            "sentence_probabilities": [],
            "compression_rate": 0.0,
            "total_sentences": 0,
            "highlighted_count": 0,
            "error": str(e)
        }


def highlight_batch(question: str, contexts: List[str], threshold: float = 0.5) -> List[dict]:
    """
    Highlight multiple contexts for the same question (batch processing).
    
    Args:
        question: The search query
        contexts: List of document texts to analyze
        threshold: Relevance threshold
        
    Returns:
        List of highlight results, one per context
    """
    return [highlight_context(question, ctx, threshold) for ctx in contexts]


def highlight_status() -> dict:
    """Return status of the semantic highlight model."""
    try:
        model = _HIGHLIGHT_MODEL
        if model is None:
            try:
                model = get_highlight_model()
            except Exception as e:
                return {
                    "loaded": False,
                    "model": "zilliz/semantic-highlight-bilingual-v1",
                    "error": str(e)
                }
        
        return {
            "loaded": True,
            "model": "zilliz/semantic-highlight-bilingual-v1",
            "device": str(getattr(model, '_target_device', 'unknown'))
        }
    except Exception as e:
        return {
            "loaded": False,
            "model": "zilliz/semantic-highlight-bilingual-v1",
            "error": str(e)
        }
