
const searchInput = document.getElementById("movieSearch");
const movieGrid = document.getElementById("movies");
const message = document.getElementById("searchMessage");

let searchTimer = null;
let currentController = null;


// ==========================================
// 1. HTML SECURITY
// ==========================================

function escapeHTML(value) {
    return String(value ?? "").replace(/[&<>"']/g, char => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#039;"
    })[char]);
}


// ==========================================
// 2. CREATE MOVIE CARD
// ==========================================

function createMovieCard(movie) {

    const posterUrl = movie.poster_url || movie.poster || "";

    const poster = posterUrl
        ? `<img
                src="${escapeHTML(posterUrl)}"
                alt="${escapeHTML(movie.title)} poster"
                loading="lazy"
                decoding="async"
                onerror="this.style.display='none';
                this.nextElementSibling.style.display='flex';"
           >`
        : "";

    return `
        <div class="movie-card">

            <div class="poster">

                ${poster}

                <div class="poster-placeholder"
                     style="display:${posterUrl ? 'none' : 'flex'}">

                    <span class="poster-icon">✦</span>

                </div>

                <span class="poster-year">
                    ${escapeHTML(movie.year || "N/A")}
                </span>

            </div>

            <div class="movie-info">

                <h3>${escapeHTML(movie.title)}</h3>

                <p>${escapeHTML(movie.genre || "Unknown")}</p>

                <button
                    class="recommend-btn"
                    type="button"
                    data-movie-id="${Number(movie.id)}"
                    data-movie-title="${escapeHTML(movie.title)}">

                    Find Similar Movies →

                </button>

            </div>

        </div>
    `;
}


// ==========================================
// 3. SEARCH MOVIES
// ==========================================

async function searchMovies(query) {

    if (currentController) {
        currentController.abort();
    }

    currentController = new AbortController();

    const controller = currentController;

    try {

        message.textContent = "Searching movies...";

        const response = await fetch(
            `/search?q=${encodeURIComponent(query)}`,
            { signal: controller.signal }
        );

        if (!response.ok) {
            throw new Error("Server error");
        }

        const movies = await response.json();

        // Ignore older requests
        if (controller !== currentController) {
            return;
        }

        movieGrid.innerHTML = "";

        if (!movies.length) {

            message.textContent = "No movies found.";

            return;
        }

        movieGrid.innerHTML = movies
            .map(movie => createMovieCard(movie))
            .join("");

        message.textContent = `${movies.length} movies found.`;

    } catch (error) {

        if (error.name === "AbortError") {
            return;
        }

        message.textContent =
            "Unable to load movies. Please try again.";

        console.error("Search error:", error);
    }
}


// ==========================================
// 4. SEARCH INPUT EVENT
// ==========================================

searchInput.addEventListener("input", function () {

    const query = this.value.trim();

    clearTimeout(searchTimer);

    if (currentController) {
        currentController.abort();
        currentController = null;
    }

    if (query.length === 0) {

        message.textContent = "";

        window.location.reload();

        return;
    }

    if (query.length < 2) {

        message.textContent = "Type at least 2 characters.";

        return;
    }

    searchTimer = setTimeout(() => {
        searchMovies(query);
    }, 400);

});


// ==========================================
// 5. MACHINE LEARNING RECOMMENDATIONS
// ==========================================

const recommendationGrid =
    document.getElementById("recommendationGrid");

const recommendationMessage =
    document.getElementById("recommendationMessage");

const recommendationTitle =
    document.getElementById("recommendationTitle");


async function getRecommendations(movieId, movieTitle) {

    recommendationTitle.textContent =
        `Movies Similar to ${movieTitle}`;

    recommendationGrid.innerHTML = "";

    recommendationMessage.textContent =
        "Finding similar movies using Machine Learning...";

    document.getElementById("recommendations")
        .scrollIntoView({
            behavior: "smooth",
            block: "start"
        });

    try {

        const response = await fetch(
            `/recommend/${encodeURIComponent(movieId)}`
        );

        const recommendations = await response.json();

        if (!response.ok) {

            throw new Error(
                recommendations.error || "Recommendation API failed"
            );

        }

        if (!recommendations.length) {

            recommendationMessage.textContent =
                "No similar movies found.";

            return;
        }

        recommendationGrid.innerHTML =
            recommendations
                .map(movie => createMovieCard(movie))
                .join("");

        recommendationMessage.textContent =
            `${recommendations.length} similar movies found using Machine Learning.`;

    } catch (error) {

        console.error("Recommendation error:", error);

        recommendationMessage.textContent =
            "Unable to load recommendations. Please try again.";

    }

}


// ==========================================
// 6. RECOMMENDATION BUTTON EVENT
// ==========================================

document.addEventListener("click", function (event) {

    const button = event.target.closest(".recommend-btn");

    if (!button) {
        return;
    }

    const movieId = Number(button.dataset.movieId);

    const movieTitle = button.dataset.movieTitle;

    if (!Number.isInteger(movieId) || movieId <= 0) {

        console.error("Invalid movie ID");

        return;
    }

    getRecommendations(movieId, movieTitle);

});
