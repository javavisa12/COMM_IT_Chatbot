from langchain_ollama import ChatOllama
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser, CommaSeparatedListOutputParser

# 1. Initialize your local LLM via Ollama
llm = ChatOllama(model="llama3.2", temperature=0.2)

# 2. Chain 1: Summarize raw notes into 3 bullet points
summary_prompt = ChatPromptTemplate.from_template(
    "Summarize the following notes into exactly 3 concise bullet points:\n\n{notes}"
)
summary_chain = summary_prompt | llm | StrOutputParser()

# 3. Chain 2: Extract tags as a Python list using CommaSeparatedListOutputParser
tag_parser = CommaSeparatedListOutputParser()
tag_prompt = ChatPromptTemplate.from_template(
    "Based on this summary, generate 3 to 5 relevant topic tags.\n"
    "{format_instructions}\n\n"
    "Summary:\n{summary}"
).partial(format_instructions=tag_parser.get_format_instructions())

tag_chain = tag_prompt | llm | tag_parser

# 4. Run the pipeline
if __name__ == "__main__":
    sample_notes = """
    We need to migrate our internal chatbot backend to FastAPI and containerize it 
    with Docker so it can run on Kubernetes. Database access must be restricted to 
    registered users, and we should enforce RBAC on the cluster. Next step is running 
    a small PoC before moving to production.
    """

    print("--- Generating Summary ---")
    summary = summary_chain.invoke({"notes": sample_notes})
    print(summary)

    print("\n--- Extracted Tags (Python List) ---")
    tags = tag_chain.invoke({"summary": summary})
    print(tags)