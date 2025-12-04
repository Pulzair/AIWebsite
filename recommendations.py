import os
import asyncio
import json
import logging
from typing import List, Dict
import httpx
from dotenv import load_dotenv
#import libraries

# load .env variables for TMDB
load_dotenv()

# api key stuff
TMDB_API_KEY = os.getenv("TMDB_API_KEY")
TMDB_BASE = "https://api.themoviedb.org/3"
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

#http request for TMDB
# automatically adds api key to all requests
# returns JSON response data
async def fetch_tmdb(client: httpx.AsyncClient, path: str, params: Dict = None):
    params = params or {}
    params["api_key"] = TMDB_API_KEY
    resp = await client.get(f"{TMDB_BASE}{path}", params=params, timeout=10.0)
    resp.raise_for_status()
    return resp.json()

# simplifies raw TMDB data
# extracts movie id etc including first 300 char of overview
# if they can't find the data it defaults
def compact_movie(m: Dict) -> Dict:
    title = m.get("title") or m.get("name") or "Unknown"
    year = (m.get("release_date") or "")[:4]
    overview = (m.get("overview") or "").replace("\n", " ")
    if len(overview) > 300:
        overview = overview[:297] + "..."
    poster = None
    if m.get("poster_path"):
        poster = f"https://image.tmdb.org/t/p/w342{m['poster_path']}"
    return {"id": m.get("id"), "title": title, "year": year, "overview": overview, "poster": poster}

# creates structured prompt for openai
def build_prompt(liked: List[Dict], candidates: List[Dict], max_candidates: int = 30) -> str:
    liked_lines = [] # from DB
    for lm in liked:
        liked_lines.append(f"- {lm['title']} ({lm.get('year','')}) — {lm.get('overview','')}")

    cand_lines = [] # candidates from TMDB API
    for cm in candidates[:max_candidates]:
        cand_lines.append(f"- id:{cm['id']} | {cm['title']} ({cm.get('year','')}) — {cm.get('overview','')}")

    prompt = (
        "You are a very helpful movie recommender.\n" # seemingly not helpful enough by my own experience
        "Given the user's liked movies and a list of candidate movies, return a JSON array (no extra text) of up to 10 recommended movies.\n"
        "Each item must be an object with keys: id (tmdb id), title, reason (one sentence).\n\n"
        "User likes:\n"
        + "\n".join(liked_lines)
        + "\n\nCandidates:\n"
        + "\n".join(cand_lines)
        + "\n\nReturn only the JSON array."
    ) # hopefully only returns the JSON array :pray
    print(prompt)
    return prompt

async def rank_candidates_with_openai(system_prompt: str, user_prompt: str, model: str = "gpt-3.5-turbo") -> List[Dict]:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not set in environment")

    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": 600,
        "temperature": 0.5,
    }
    #system prompt
    # gives it to the AI using httpx (cause this works at school without hotspot)
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data_json = resp.json()
        except httpx.HTTPStatusError as e:
            # bug fixing stuff cause I was having trouble
            body = e.response.text if e.response is not None else ""
            raise RuntimeError(f"OpenAI API error {e.response.status_code}: {body}") from e
        except Exception as e:
            raise RuntimeError(f"Failed to call OpenAI API: {e}") from e

    # extract text content from Chat
    try:
        text = data_json["choices"][0]["message"]["content"]
    except Exception:
        text = ""

    # try a whole bunch of stuff to extract data based on mutiple response formats
    try:
        start = text.find("[")
        json_text = text[start:]
        data = json.loads(json_text)
    except Exception:
        try:
            data = json.loads(text)
            # if a dict extract it
            if isinstance(data, dict):
                for v in data.values():
                    if isinstance(v, list):
                        data = v
                        break
        except Exception:
            data = []
    return data

async def recommend_for_saved_movies(saved_movie_ids: List[int], limit_per_movie: int = 8) -> List[Dict]:
    saved_set = set(saved_movie_ids)
    async with httpx.AsyncClient(timeout=5.0) as client:
        liked = []
        #fetch user saved movies, up to 10
        for mid in saved_movie_ids[:10]:
            try:
                data = await fetch_tmdb(client, f"/movie/{mid}", {"language": "en-US"})
                liked.append(compact_movie(data))
            except Exception:
                continue
        # gather candidates from TMDB
        candidates_map = {}
        for mid in saved_movie_ids[:10]:
            try:
                rec = await fetch_tmdb(client, f"/movie/{mid}/recommendations", {"language": "en-US", "page": 1})
                sim = await fetch_tmdb(client, f"/movie/{mid}/similar", {"language": "en-US", "page": 1})
                for r in rec.get("results", [])[:limit_per_movie]:
                    # Skip if already saved
                    if r["id"] not in saved_set:
                        candidates_map[r["id"]] = r
                for s in sim.get("results", [])[:limit_per_movie]:
                    # Skip if already saved
                    if s["id"] not in saved_set:
                        candidates_map[s["id"]] = s
            except Exception:
                continue

        if not candidates_map:
            try:
                pop = await fetch_tmdb(client, "/movie/popular", {"language": "en-US", "page": 1})
                for p in pop.get("results", [])[:50]:
                    # Skip if already saved
                    if p["id"] not in saved_set:
                        candidates_map[p["id"]] = p
            except Exception:
                pass

        candidates = [compact_movie(v) for v in candidates_map.values()]

    if not candidates:
        return []

    system = "You are a helpful movie recommender." # hopefully
    user_prompt = build_prompt(liked, candidates, max_candidates=30)
    # AI Prompt
    try:
        ranked = await rank_candidates_with_openai(system, user_prompt, model="gpt-3.5-turbo")
    except Exception:
        ranked = []

    id_to_candidate = {c["id"]: c for c in candidates}
    results = []
    for item in ranked[:5]:
        try:
            mid = int(item.get("id"))
        except Exception:
            mid = None
        # Double-check it's not saved cause one of the previous checks doesn't work 
        if mid and mid not in saved_set:
            entry = {"id": mid, "title": item.get("title"), "reason": item.get("reason")}
            cand = id_to_candidate.get(mid)
            if cand:
                entry["poster"] = cand.get("poster")
            else:
                entry["poster"] = None
            results.append(entry)

    # Final filter to ensure no saved movies are returned
    results = [r for r in results if r.get("id") not in saved_set]

    return results


async def get_villain_overview(movie_title: str, movie_overview: str) -> str:
    # quite humuorous if i do say so myself 
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not set in environment")

    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    # build prompt
    prompt = f"""Rewrite this movie plot from the villain's perspective, making the villain the protagonist and hero of their own story. Write it in third person, as if telling the villain's side of the story. Keep it to 2-3 sentences, witty and entertaining. Focus on the villain's goals and why their plan made sense.

Movie: {movie_title}
Original plot: {movie_overview}

Write ONLY the villain's version, nothing else."""

    payload = {
        "model": "gpt-3.5-turbo",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 150, # to not waste your money
        "temperature": 0.7,
    }

    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data_json = resp.json()
            text = data_json["choices"][0]["message"]["content"].strip()
            return text
        except Exception as e:
            # fallback to original overview if AI fails for some reason
            return movie_overview


async def get_similar_movies_for_id(movie_id: int, limit: int = 5) -> List[Dict]:
    try:
        # Get the main movie details
        async with httpx.AsyncClient(timeout=5.0) as client:
            main_movie = await fetch_tmdb(client, f"/movie/{movie_id}", {"language": "en-US"})
            
            # Get similar from TMDB (and recommendations)
            sim_task = asyncio.create_task(fetch_tmdb(client, f"/movie/{movie_id}/similar", {"language": "en-US", "page": 1}))
            rec_task = asyncio.create_task(fetch_tmdb(client, f"/movie/{movie_id}/recommendations", {"language": "en-US", "page": 1}))
            
            sim, rec = await asyncio.gather(sim_task, rec_task, return_exceptions=True)
            
            # Handle erros
            sim = sim if not isinstance(sim, Exception) else {"results": []}
            rec = rec if not isinstance(rec, Exception) else {"results": []}
            
            candidates_map = {}
            for s in sim.get("results", [])[:15]:
                candidates_map[s["id"]] = s
            for r in rec.get("results", [])[:15]:
                candidates_map[r["id"]] = r
            # Ensure we don't include the original movie in candidates
            candidates_map.pop(movie_id, None)
            
            if not candidates_map:
                logging.info(f"No similar movies found for movie {movie_id}") # debugging stuff
                return []
            
            candidates = [compact_movie(v) for v in candidates_map.values()]
        
        # Use Chat to rank them
        main_compact = compact_movie(main_movie)
        system = "You are a helpful movie recommender." # hopefully
        user_prompt = build_prompt([main_compact], candidates, max_candidates=30)
        
        try:
            ranked = await rank_candidates_with_openai(system, user_prompt, model="gpt-3.5-turbo") # call ranking func
        except Exception as e:
            logging.warning(f"OpenAI ranking failed: {e}, falling back to first {limit} candidates")
            ranked = [] # debug stuff
        
        id_to_candidate = {c["id"]: c for c in candidates}
        results = []
        
        # If OpenAI ranking succeeded, use it
        if ranked:
            for item in ranked[:limit]:
                try:
                    mid = int(item.get("id"))
                except Exception:
                    mid = None
                # Skip the original movie if model suggests it
                if mid and mid != movie_id:
                    entry = {"id": mid, "title": item.get("title"), "reason": item.get("reason")}
                    cand = id_to_candidate.get(mid)
                    if cand:
                        entry["poster"] = cand.get("poster")
                    else:
                        entry["poster"] = None
                    results.append(entry)
        else:
            # Fallback to first candidates without ranking
            for cand in list(candidates_map.values())[:limit]:
                compact = compact_movie(cand)
                compact["reason"] = ""
                results.append(compact)
        
        return results
    except asyncio.TimeoutError: # timeout errors etc
        logging.warning(f"Timeout fetching similar movies for {movie_id}")
        return []
    except Exception as e:
        logging.warning(f"Failed to fetch similar movies {movie_id}: {e}")
        return []
