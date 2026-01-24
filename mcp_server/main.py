import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from typing import List, Optional

# It's good practice to use the absolute import path
# This assumes you run the server with `uvicorn mcp_server.main:app` from the project root
from mcp_server.rag import search_library

# --- FastAPI App Initialization ---
app = FastAPI(
    title="Podlab MCP RAG Server",
    description="A server providing Retrieval-Augmented Generation (RAG) capabilities over a curated set of documentation.",
    version="1.0.0",
    host="0.0.0.0",
    port="8000",
)

# --- API Models ---
class SearchRequest(BaseModel):
    library_name: str = Field(..., description="The name of the documentation library to search within (e.g., 'nextjs', 'fastapi').")
    search_term: str = Field(..., description="The query or term to search for.")
    limit: Optional[int] = Field(5, ge=1, le=20, description="The maximum number of results to return.")

class SearchResult(BaseModel):
    source: str
    content: str
    score: float

class ErrorResponse(BaseModel):
    error: str

# --- API Endpoints ---
@app.post(
    "/search",
    response_model=List[SearchResult],
    responses={404: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Search a documentation library"
)
async def search(request: SearchRequest):
    """
    Performs a semantic search within a specific library's documentation.

    - **library_name**: Must match one of the directories in `llm-docs`.
    - **search_term**: The natural language query for the search.
    - **limit**: The number of top results to retrieve.

    The first time a library is queried, the server will index its documentation, which may cause a delay. Subsequent queries will be much faster.
    """
    try:
        results = search_library(request.library_name, request.search_term, request.limit)
        
        # Check if the search function returned an error message
        if results and "error" in results[0]:
            error_message = results[0]["error"]
            if "not found" in error_message:
                raise HTTPException(status_code=404, detail=error_message)
            else:
                raise HTTPException(status_code=500, detail=error_message)

        return results
    except Exception as e:
        # Catch any other unexpected errors
        raise HTTPException(status_code=500, detail=f"An unexpected error occurred: {str(e)}")

# --- Server Execution ---
if __name__ == "__main__":
    # This allows running the server directly for development
    # For production, it's better to use a process manager like Gunicorn or Uvicorn directly
    print("Starting MCP RAG Server...")
    print("To access the interactive API docs, visit http://0.0.0.0:8000/docs")
    uvicorn.run(app, host="0.0.0.0", port=8000)
