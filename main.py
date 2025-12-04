import logging
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.templating import Jinja2Templates
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
import httpx
import asyncio
import os
from dotenv import load_dotenv
from database import init_db, get_all_movies, add_movie_to_db, remove_movie_from_db, update_movie_in_db, Movie
from recommendations import recommend_for_saved_movies, get_villain_overview, get_similar_movies_for_id
from collections import Counter 
import uvicorn
#import libraries

#setup logging functionality
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logging.info("Application starting up...")

app = FastAPI()
templates = Jinja2Templates(directory="templates") #setup Jinja2 for html references
app.mount("/static", StaticFiles(directory="static"), name="static")

load_dotenv() #load the enviroment variables from .env

# get the keys without putting in the code for data concerns etc 
TMDB_API_KEY = os.getenv("TMDB_API_KEY")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
# if you forget to put tmdb key in
if not TMDB_API_KEY:
    raise ValueError(
        "TMDB_API_KEY not found in environment variables. Please set it in your .env file or environment."
    ) 
TMDB_BASE_URL = "https://api.themoviedb.org/3"

@app.get("/") # homepage typa thing with no extension
async def home(request: Request):
    movies = get_all_movies()
    movies_sorted = sorted(movies, key = lambda x : x.rating, reverse=True)
    #sort movies by rating, higher is first
    return templates.TemplateResponse(
        "index.html", {"request": request, "movies": movies_sorted}
    )
    # call the html code index.html being the homepage

@app.get("/search") # search function
async def search(request: Request, query: str):
    try:
        async with httpx.AsyncClient() as client: # connect to TMDB API
            response = await client.get(
                f"{TMDB_BASE_URL}/search/movie",
                params={
                    "api_key": TMDB_API_KEY,
                    "query": query,
                    "language": "en-US",
                    "page": 1,
                    "include_adult": False,
                }, # parameters
            )
            response.raise_for_status() # raise error if occured
            response_data = response.json() # json reponse
            if "results" not in response_data or not isinstance(response_data["results"], list):
                logging.error(f"Unexpected response format from TMDb for query '{query}': 'results' key missing or not a list.")
                raise HTTPException(status_code=500, detail="Unexpected response format from TMDb.") # error if bad response from TMDB
            results = response_data["results"] # results is from the data
            movies = [ 
                Movie(
                    id=movie["id"],
                title=movie["title"],
                year=movie["release_date"][:4] if movie.get("release_date") else None,
                poster_path=f"https://image.tmdb.org/t/p/w500{movie['poster_path']}"
                if movie.get("poster_path")
                else None,
            ) #for each movie have all this stuff
            for movie in results[:10]  # only first 10 movies, can change if wanted to display more
        ]
        # use search_results.html for the frontend
        return templates.TemplateResponse(
            "search_results.html",
            {"request": request, "movies": movies, "query": query},
        )
    except httpx.RequestError as e: # if TMDB gives error give error for debugging etc
        logging.error(f"TMDb API request error for query '{query}': {e}")
        raise HTTPException(status_code=503, detail="Could not connect to the movie service.") # no connect
    except httpx.HTTPStatusError as e:
        logging.error(f"TMDb API error for query '{query}': Status {e.response.status_code}")
        raise HTTPException(status_code=e.response.status_code, detail="Failed to fetch movies from TMDb.") # no results

# stats page 
@app.get("/stats")
async def statistics(request: Request):
    movies = get_all_movies()
    total_movies = len(movies)
    # length of movies watched
    ratings = [m.rating for m in movies if m.rating is not None] # average rating type stuff
    avg_rating = round(sum(ratings) / len(ratings), 2) if ratings else None

    #use counter libarary to count stuff
    actor_counts = Counter()
    director_counts = Counter()
    actor_profiles = {}
    director_profiles = {}
    genre_counts = Counter()
    runtimes = []

    semaphore = asyncio.Semaphore(6) 
    #semaphore is an internal counter that is used here from asyncio library

    async with httpx.AsyncClient(timeout=15.0) as client: # get data from each movie
        async def fetch_movie_details(movie):
            async with semaphore:
                try:
                    resp = await client.get(
                        f"{TMDB_BASE_URL}/movie/{movie.id}",
                        params={"api_key": TMDB_API_KEY, "append_to_response": "credits", "language": "en-US"},
                    )
                    resp.raise_for_status()
                    data = resp.json()

                    rt = data.get("runtime") #runtime
                    if isinstance(rt, (int, float)):
                        runtimes.append(rt)

                    for g in data.get("genres", []):
                        name = g.get("name") # related genres
                        if name:
                            genre_counts[name] += 1

                    credits = data.get("credits", {})
                    for cast in credits.get("cast", [])[:10]:
                        name = cast.get("name") # actors directors etc
                        if name:
                            actor_counts[name] += 1
                            p = cast.get("profile_path")
                            if p and name not in actor_profiles: # with related picture
                                actor_profiles[name] = f"https://image.tmdb.org/t/p/w92{p}"

                    for crew in credits.get("crew", []):
                        if crew.get("job") == "Director":
                            name = crew.get("name")
                            if name:
                                director_counts[name] += 1
                                p = crew.get("profile_path") # same as actor
                                if p and name not in director_profiles:
                                    director_profiles[name] = f"https://image.tmdb.org/t/p/w92{p}"
                except Exception as e: # if error return error
                    logging.warning(f"Failed to fetch TMDb details for movie {movie.id}: {e}")
        tasks = [fetch_movie_details(m) for m in movies]
        if tasks:
            await asyncio.gather(*tasks) # gather all tasks
    top_actors = actor_counts.most_common(10) # n most common elements
    top_directors = director_counts.most_common(10)
    top_genres = genre_counts.most_common(10)
    avg_runtime = round(sum(runtimes) / len(runtimes), 1) if runtimes else None # average stuff, if no movies return none

    enriched_actors = [] # enriched just being to add the pictures
    for name, count in top_actors:
        enriched_actors.append({"name": name, "count": count, "profile": actor_profiles.get(name)})

    enriched_directors = [] # same as actors
    for name, count in top_directors:
        enriched_directors.append({"name": name, "count": count, "profile": director_profiles.get(name)})

    try: # debugging stuff cause it wasn't working. just tracking saved actor profiles etc
        logging.info(f"Collected {len(actor_profiles)} actor profiles, {len(director_profiles)} director profiles. Sample actors: {list(actor_profiles.items())[:5]}")
    except Exception:
        pass

    #use statistics.html for this page on the website
    return templates.TemplateResponse(
        "statistics.html",
        {
            "request": request,
            "total_movies": total_movies,
            "avg_rating": avg_rating,
            "avg_runtime": avg_runtime,
            "top_actors": enriched_actors,
            "top_directors": enriched_directors,
            "top_genres": top_genres,
            "movies": movies,
        },
    )

# AI recommendations page
@app.get("/recommendations")
async def recommendations(request: Request):
    movies = get_all_movies()
    # list of saved ids to not recommend twice
    saved_ids = [m.id for m in movies]
    recs = [] # recommended (slang language i suppose)
    try:
        recs = await recommend_for_saved_movies(saved_ids)
    except Exception as e:
        logging.error(f"Recommendation generation failed: {e}")
    # check no saved movies
    try:
        recs = [r for r in recs if r.get("id") not in saved_ids]
    except Exception:
        recs = [] # if error return empty list
        #use recommednations html stuff
    return templates.TemplateResponse(
        "recommendations.html",
        {"request": request, "recommendations": recs, "saved_count": len(saved_ids)},
    )

#delete
@app.post("/delete-movie")
async def delete_movie(movie_id: int = Form(...),):
    remove_movie_from_db(movie_id) # remove
    logging.info(f"Movie ID: {movie_id} removed") # debug
    return RedirectResponse(url="/", status_code=303)

#update
@app.post("/update-movie")
async def update_move(movie_id: int = Form(...), rating: int = Form(...),):
    update_movie_in_db(movie_id, rating) # change rating
    logging.info(f"Movie ID: {movie_id} rating updated to {rating}") # debug
    return RedirectResponse(url="/", status_code=303) # return to home (same as all CRUD)

#add
@app.post("/add-movie")
async def add_movie(
    movie_id: int = Form(...),
    rating: int = Form(...),
):
    if rating < 1 or rating > 5:
        raise HTTPException(status_code=400, detail="Rating must be between 1 and 5") # if rating invalid
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{TMDB_BASE_URL}/movie/{movie_id}",
                params={"api_key": TMDB_API_KEY, "language": "en-US"},
                timeout=10.0,
            )
            response.raise_for_status()
            data = response.json()

            title = data.get("title") or data.get("original_title")
            release_date = data.get("release_date")
            year = release_date[:4] if release_date else None
            poster_path = (
                f"https://image.tmdb.org/t/p/w500{data['poster_path']}"
                if data.get("poster_path")
                else None
            )
        # to collect data about movie to save to DB
    except httpx.RequestError as e: # if error return related error
        logging.error(f"TMDb API request error when fetching movie {movie_id}: {e}")
        raise HTTPException(status_code=503, detail="Could not connect to TMDb to fetch movie details.")
    except httpx.HTTPStatusError as e:
        status = e.response.status_code if e.response is not None else 'unknown'
        logging.error(f"TMDb API error when fetching movie {movie_id}: status {status}")
        if e.response is not None and e.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Movie not found on TMDb.")
        raise HTTPException(status_code=502, detail="Failed to fetch movie details from TMDb.")
    if not title:
        logging.error(f"TMDb returned no title for movie id {movie_id}: {data}")
        raise HTTPException(status_code=502, detail="TMDb returned incomplete movie data.")
    add_movie_to_db(movie_id, title, year, poster_path, rating)
    logging.info(f"Movie '{title}' (ID: {movie_id}) added with rating: {rating}.")
    return RedirectResponse(url="/", status_code=303)

# singular movie view
@app.get("/movie/{movie_id}")
async def movie_detail(request: Request, movie_id: int):
    # fetch movie details from TMDB
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{TMDB_BASE_URL}/movie/{movie_id}",
                params={"api_key": TMDB_API_KEY, "language": "en-US"},
            )
            resp.raise_for_status()
            movie_data = resp.json()
    # if error log error
    except httpx.HTTPStatusError as e:
        if e.response is not None and e.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Movie not found.")
        raise HTTPException(status_code=502, detail="Failed to fetch movie from TMDb.")
    except Exception as e:
        logging.error(f"Error fetching movie {movie_id}: {e}")
        raise HTTPException(status_code=503, detail="Service unavailable.")

    # read data
    title = movie_data.get("title") or "Unknown"
    year = (movie_data.get("release_date") or "")[:4]
    poster_path = (
        f"https://image.tmdb.org/t/p/w500{movie_data['poster_path']}"
        if movie_data.get("poster_path")
        else None
    )
    overview = movie_data.get("overview") or "No overview available."
    runtime = movie_data.get("runtime")
    genres = [g["name"] for g in movie_data.get("genres", [])]

    # AI calls
    villain_overview = overview  # Default fallback if needed
    similar_movies = []
    
    try:
        # Run both operations at same time
        villain_task = asyncio.create_task(get_villain_overview(title, overview))
        similar_task = asyncio.create_task(get_similar_movies_for_id(movie_id, limit=5))
        #timeout if needed
        villain_overview, similar_movies = await asyncio.wait_for(
            asyncio.gather(villain_task, similar_task, return_exceptions=True),
            timeout=8.0
        )
        # exceptions and errors
        if isinstance(villain_overview, Exception):
            logging.warning(f"Failed to get villain overview for {title}: {villain_overview}")
            villain_overview = overview
        if isinstance(similar_movies, Exception):
            logging.warning(f"Failed to get similar movies for {movie_id}: {similar_movies}")
            similar_movies = []
    #more timeout
    except asyncio.TimeoutError:
        logging.warning(f"Timeout fetching AI content for movie {movie_id}")
        villain_overview = overview
        similar_movies = []
    except Exception as e:
        logging.warning(f"Error in parallel AI fetch for {movie_id}: {e}")
        villain_overview = overview
        similar_movies = []
    # movie_detail.html template for html
    return templates.TemplateResponse(
        "movie_detail.html",
        {
            "request": request,
            "movie_id": movie_id,
            "title": title,
            "year": year,
            "poster_path": poster_path,
            "villain_overview": villain_overview,
            "runtime": runtime,
            "genres": genres,
            "similar_movies": similar_movies,
        },
    )

# run app through uvicorn
if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
