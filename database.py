import sqlite3
from typing import List
from pydantic import BaseModel
from typing import Optional
#import libraries

DATABASE_NAME = "movies.db"
# as saved in folder

#movie class to be used
class Movie(BaseModel):
    id: int
    title: str
    year: Optional[str] = None
    poster_path: Optional[str] = None
    rating: Optional[int] = None

#init db if not already there
def init_db(conn=None): 
    supplied_conn = bool(conn)
    if not conn:
        conn = sqlite3.connect(DATABASE_NAME) # conn allows to write sql to database
    try:
        c = conn.cursor() # checks if table if not it adds table 
        c.execute("""
            CREATE TABLE IF NOT EXISTS movies
            (id INTEGER PRIMARY KEY,
             title TEXT NOT NULL,
             year TEXT,
             poster_path TEXT,
             rating INTEGER NOT NULL)
        """)
        conn.commit()
    finally:
        if not supplied_conn and conn:  
            conn.close()    

def get_all_movies() -> List[Movie]:
    with sqlite3.connect(DATABASE_NAME) as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM movies") # select all from movies table
        movies = [
            Movie(
                id=row[0], title=row[1], year=row[2], poster_path=row[3], rating=row[4]
            )
            for row in c.fetchall()
        ] # build movies list of individual movie objects
        return movies

def update_movie_in_db (movie_id: int, rating: int):
    with sqlite3.connect(DATABASE_NAME) as conn:
        c=conn.cursor()
        sql = "UPDATE movies SET rating = ? WHERE id = ?" 
        params = (rating, movie_id) # sets the ? in the above sql
        c.execute(sql, params)
        conn.commit()

def remove_movie_from_db (movie_id: int):
    with sqlite3.connect(DATABASE_NAME) as conn:
        c = conn.cursor()
        c.execute (
            "DELETE FROM movies WHERE id = ?",
            (movie_id,),
        )
        conn.commit() # delete the movie based on movie id

def add_movie_to_db(
    movie_id: int, title: str, year: str, poster_path: str, rating: int
): # add movie with all related info
    with sqlite3.connect(DATABASE_NAME) as conn:
        c = conn.cursor()
        c.execute(
            "INSERT INTO movies (id, title, year, poster_path, rating) VALUES (?, ?, ?, ?, ?)",
            (movie_id, title, year, poster_path, rating),
        )
        conn.commit()
