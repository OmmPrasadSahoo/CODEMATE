import os
import json
from typing import Optional, Dict
from flask import Flask, request, jsonify, make_response, render_template
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
import chromadb
from sentence_transformers import SentenceTransformer
from google_auth_oauthlib.flow import Flow

# Configuration
HOST = os.getenv("HOST", "localhost")
PORT = int(os.getenv("PORT", "5000"))
app = Flask(__name__)

# Initialize ChromaDB (Persistent)
VECTOR_DIR = os.getenv("VECTOR_DB_DIR", "data/vectorstore")
chroma_client = chromadb.PersistentClient(path=VECTOR_DIR)

try:
    collection = chroma_client.get_collection(name="user_docs")
except Exception:
    collection = chroma_client.create_collection(name="user_docs")

# Sentence-transformers embedder
EMBED_MODEL_NAME = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
embedder = SentenceTransformer(EMBED_MODEL_NAME)

# Google OAuth2 configuration
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
OAUTH_REDIRECT = os.getenv("GOOGLE_OAUTH_REDIRECT", f"http://{HOST}:{PORT}/oauth2callback")
OAUTH_SCOPES = os.getenv(
    "ALLOWED_OAUTH_SCOPES",
    "https://www.googleapis.com/auth/drive.readonly https://www.googleapis.com/auth/documents.readonly openid email profile"
).split()

def _save_tokens_for_chat(chat_id: str, creds: Credentials):
    tdir = os.path.join("data", "google_tokens")
    os.makedirs(tdir, exist_ok=True)
    path = os.path.join(tdir, f"{chat_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write(creds.to_json())

def _load_tokens_for_chat(chat_id: str) -> Optional[Credentials]:
    path = os.path.join("data", "google_tokens", f"{chat_id}.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return Credentials.from_authorized_user_info(json.load(f))

# Placeholder functions and variables
def _get_or_set_chat_id():
    return "default_chat"

def _messages_for_llm(chat_id):
    return []

def groq_chat(messages):
    return "This is a response from a model."

class DummyStore:
    def __init__(self):
        self.store = {}
    def add(self, chat_id, role, message):
        self.store.setdefault(chat_id, []).append({"role": role, "message": message})

STORE = DummyStore()

@app.route("/login")
def login():
    chat_id = _get_or_set_chat_id()
    flow = Flow.from_client_config(
        {"web": {
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token"
        }},
        scopes=OAUTH_SCOPES,
        redirect_uri=OAUTH_REDIRECT
    )
    auth_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent"
    )
    resp = jsonify({"auth_url": auth_url})
    resp.set_cookie("oauth_state", state, max_age=300)
    return resp

@app.route("/ask", methods=["POST"])
def ask():
    chat_id = _get_or_set_chat_id()
    data = request.get_json(force=True)
    user_input = data.get("question", "")
    combined_user_text = user_input  

    # RAG logic
    RAG_THRESHOLD = float(os.getenv("RAG_SIMILARITY_THRESHOLD", "0.65"))
    retrieved = retrieve(user_input, top_k=4)

    need_fallback = False
    retrieval_text_block = ""
    if not retrieved:
        need_fallback = True
    else:
        top_dist = retrieved[0]["distance"]
        top_sim = 1.0 - float(top_dist) if top_dist is not None else 0.0
        if top_sim < RAG_THRESHOLD:
            need_fallback = True
        else:
            retrieval_text_block = "\n\n--- Retrieved from your documents ---\n"
            for r in retrieved:
                title = r["meta"].get("title") or r["meta"].get("doc_id")
                idx = r["meta"].get("chunk_index")
                retrieval_text_block += f"[{title}#{idx}] {r['text']}\n\n"

    if need_fallback:
        fallback_notice = (
            "I could not find a confident answer in your provided documents. "
            "I will answer using my general knowledge and also mention that docs did not contain the answer.\n\n"
        )
        messages = _messages_for_llm(chat_id)
        messages.append({"role": "system", "content": "If no relevant content is found in the user's documents, explicitly state this then answer from general knowledge."})
        messages.append({"role": "user", "content": fallback_notice + combined_user_text})
        assistant_reply = groq_chat(messages)
        final_reply = "Note: Answer not found in user's documents.\n\n" + assistant_reply
    else:
        messages = _messages_for_llm(chat_id)
        messages.append({"role": "system", "content": "You are an assistant that uses user documents as a source. If content below answers the question, use it and cite [title#chunk] references. If content is not enough, say so and then answer from general knowledge."})
        messages.append({"role": "user", "content": combined_user_text + "\n\nContext from user's docs:\n" + retrieval_text_block})
        assistant_reply = groq_chat(messages)
        final_reply = assistant_reply

    STORE.add(chat_id, "assistant", final_reply)
    return jsonify({"answer": final_reply, "attachments": []})

@app.route("/oauth2callback")
def oauth2callback():
    chat_id = _get_or_set_chat_id()
    state = request.cookies.get("oauth_state")
    flow = Flow.from_client_config(
        {"web": {
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token"
        }},
        scopes=OAUTH_SCOPES,
        state=state,
        redirect_uri=OAUTH_REDIRECT
    )
    flow.fetch_token(authorization_response=request.url)
    creds = flow.credentials
    _save_tokens_for_chat(chat_id, creds)
    return make_response(render_template("index.html"))

@app.route("/list_docs", methods=["GET"])
def list_docs():
    chat_id = _get_or_set_chat_id()
    creds = _load_tokens_for_chat(chat_id)
    if not creds:
        return jsonify({"error": "not_authenticated"}), 401
    drive = build('drive', 'v3', credentials=creds, cache_discovery=False)
    q = "mimeType='application/vnd.google-apps.document' and trashed=false"
    resp = drive.files().list(q=q, fields="files(id, name, mimeType, modifiedTime)").execute()
    items = resp.get("files", [])
    return jsonify({"docs": items})

def extract_plaintext_from_google_doc(doc_resource: Dict) -> str:
    parts = []
    for e in doc_resource.get("body", {}).get("content", []):
        if "paragraph" in e:
            for elem in e["paragraph"].get("elements", []):
                text_run = elem.get("textRun")
                if text_run and "content" in text_run:
                    parts.append(text_run["content"])
    return "".join(parts)

@app.route("/import_docs", methods=["POST"])
def import_docs():
    chat_id = _get_or_set_chat_id()
    creds = _load_tokens_for_chat(chat_id)
    if not creds:
        return jsonify({"error": "not_authenticated"}), 401
    payload = request.get_json(force=True) or {}
    doc_ids = payload.get("doc_ids", [])
    if not doc_ids:
        return jsonify({"error": "no_docs"}), 400

    docs_client = build('docs', 'v1', credentials=creds, cache_discovery=False)
    drive = build('drive', 'v3', credentials=creds, cache_discovery=False)
    imported = []
    for doc_id in doc_ids:
        try:
            doc = docs_client.documents().get(documentId=doc_id).execute()
            text = extract_plaintext_from_google_doc(doc)
            if not text:
                exported = drive.files().export(fileId=doc_id, mimeType='text/plain').execute()
                text = exported.decode("utf-8") if isinstance(exported, bytes) else str(exported)
            chunks = []
            chunk_size = 1000
            for i in range(0, len(text), chunk_size):
                chunk_text = text[i:i + chunk_size].strip()
                if chunk_text:
                    chunks.append(chunk_text)
            embeddings = embedder.encode(chunks, show_progress_bar=False, convert_to_numpy=True)
            ids = [f"{doc_id}__{i}" for i in range(len(chunks))]
            metadatas = [{"doc_id": doc_id, "title": doc.get("title", ""), "chunk_index": i} for i in range(len(chunks))]
            collection.add(documents=chunks, embeddings=embeddings.tolist(), ids=ids, metadatas=metadatas)
            imported.append({"doc_id": doc_id, "title": doc.get("title", "")})
        except Exception as e:
            app.logger.exception("Import doc failed for %s", doc_id)
            continue
    chroma_client.persist()
    return jsonify({"imported": imported})

def retrieve(query: str, top_k: int = 4):
    q_emb = embedder.encode([query], convert_to_numpy=True)[0].tolist()
    results = collection.query(
        query_embeddings=[q_emb],
        n_results=top_k,
        include=["metadatas", "distances", "documents"]
    )
    docs = []
    if results and results["documents"]:
        for doc_text, meta, dist in zip(results["documents"][0], results["metadatas"][0], results["distances"][0]):
            docs.append({"text": doc_text, "meta": meta, "distance": dist})
    return docs

if __name__ == "__main__":
    app.run(host=HOST, port=PORT)
