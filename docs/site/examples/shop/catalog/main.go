package main

import (
	"database/sql"
	"encoding/json"
	"net/http"
	"os"
)

type Item struct {
	ID    string `json:"id"`
	Name  string `json:"name"`
	Price int    `json:"price"`
}

type Store interface {
	Load(id string) (Item, error)
}

type sqlStore struct{ db *sql.DB }

func (s sqlStore) Load(id string) (Item, error) {
	var it Item
	err := s.db.QueryRow("SELECT id, name, price FROM items WHERE id = $1", id).
		Scan(&it.ID, &it.Name, &it.Price)
	return it, err
}

type server struct{ store Store }

func (srv server) getItem(w http.ResponseWriter, r *http.Request) {
	it, err := srv.store.Load(r.PathValue("id"))
	if err != nil {
		http.Error(w, "not found", http.StatusNotFound)
		return
	}
	json.NewEncoder(w).Encode(it)
}

func main() {
	db, _ := sql.Open("postgres", os.Getenv("DATABASE_URL"))
	srv := server{store: sqlStore{db: db}}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /items/{id}", srv.getItem)
	http.ListenAndServe(":8080", mux)
}
