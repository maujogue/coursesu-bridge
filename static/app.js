const WS_URL = "ws://127.0.0.1:3789";
const COURSESU_HOME_URL = "https://www.coursesu.com/";

const defaultIngredients = [
  { name: "beurre", displayQuantity: "250 g", cartQuantity: 1 },
  { name: "lait", displayQuantity: "1 L", cartQuantity: 1 },
  { name: "pate brisee", displayQuantity: "1", cartQuantity: 1 }
];

const els = {
  welcomeView: document.querySelector("#welcomeView"),
  shopView: document.querySelector("#shopView"),
  completeView: document.querySelector("#completeView"),
  promptForm: document.querySelector("#promptForm"),
  promptInput: document.querySelector("#promptInput"),
  promptStartBtn: document.querySelector("#promptStartBtn"),
  ingredientReview: document.querySelector("#ingredientReview"),
  ingredientList: document.querySelector("#ingredientList"),
  confirmIngredientsBtn: document.querySelector("#confirmIngredientsBtn"),
  connectionLabel: document.querySelector("#connectionLabel"),
  recipeTitle: document.querySelector("#recipeTitle"),
  recipeSummary: document.querySelector("#recipeSummary"),
  newRunBtn: document.querySelector("#newRunBtn"),
  ingredientsInput: document.querySelector("#ingredientsInput"),
  startBtn: document.querySelector("#startBtn"),
  currentName: document.querySelector("#currentName"),
  targetQty: document.querySelector("#targetQty"),
  backBtn: document.querySelector("#backBtn"),
  skipBtn: document.querySelector("#skipBtn"),
  retryBtn: document.querySelector("#retryBtn"),
  mostRelevantBtn: document.querySelector("#mostRelevantBtn"),
  priceBtn: document.querySelector("#priceBtn"),
  weightBtn: document.querySelector("#weightBtn"),
  uOnlyBtn: document.querySelector("#uOnlyBtn"),
  welcomeErrorBox: document.querySelector("#welcomeErrorBox"),
  errorBox: document.querySelector("#errorBox"),
  products: document.querySelector("#products"),
  prevPageBtn: document.querySelector("#prevPageBtn"),
  nextPageBtn: document.querySelector("#nextPageBtn")
};

let socket = null;
let latestState = null;
let reconnectTimer = null;
let productPage = 0;
let itemsPerPage = 6;
let lastPageKey = "";
let lastProductsRenderKey = "";
let lastLoadingKey = "";

els.ingredientsInput.value = JSON.stringify(defaultIngredients, null, 2);

function connect() {
  clearTimeout(reconnectTimer);
  socket = new WebSocket(WS_URL);

  socket.addEventListener("open", () => {
    els.connectionLabel.textContent = "Connecte";
    send({ type: "GET_STATE" });
  });

  socket.addEventListener("message", event => {
    const message = JSON.parse(event.data);
    if (message.type === "STATE") {
      latestState = message;
      render(message);
    }
  });

  socket.addEventListener("close", () => {
    els.connectionLabel.textContent = "Reconnexion...";
    reconnectTimer = setTimeout(connect, 800);
  });
}

function send(message) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify(message));
}

function startFromPrompt() {
  const query = els.promptInput.value.trim();
  if (!query) {
    showError("Dis au chef ce que tu veux cuisiner.", true);
    els.promptInput.focus();
    return;
  }

  openCoursesUTabIfNeeded();
  showPromptLoading(true);
  send({ type: "START_FROM_PROMPT", query });
}

function startRunFromJson() {
  let ingredients;
  try {
    ingredients = JSON.parse(els.ingredientsInput.value);
  } catch (error) {
    showError(`JSON invalide : ${error.message}`, true);
    return;
  }

  if (!Array.isArray(ingredients)) {
    showError("Le panneau technique doit contenir un tableau JSON.", true);
    return;
  }

  openCoursesUTabIfNeeded();
  send({ type: "START_RUN", ingredients });
}

function openCoursesUTabIfNeeded() {
  if (latestState?.coursesuConnected) return;

  const tab = window.open(COURSESU_HOME_URL, "coursesu-bridge-tab", "noopener,noreferrer");

  if (!tab) {
    showError("Le navigateur a bloque l'onglet Courses U. Ouvre https://www.coursesu.com/ une fois, puis relance.", true);
    return;
  }

  window.focus?.();
}

function render(state) {
  const inRun = Boolean(state.total || state.status !== "idle");
  els.welcomeView.hidden = inRun && state.llmStatus !== "failed";
  els.shopView.hidden = !inRun || state.llmStatus === "generating";
  els.completeView.hidden = !state.finished;
  els.connectionLabel.textContent = state.connectionLabel || "Connecte";
  showPromptLoading(state.llmStatus === "generating");
  renderIngredientReview(state);

  if (state.lastError) {
    showError(state.lastError, !inRun || state.llmStatus === "failed");
  } else {
    hideError();
  }

  if (!inRun || state.llmStatus === "generating") return;

  els.recipeTitle.textContent = state.recipeTitle || "Liste de courses";
  els.recipeSummary.textContent = state.recipeSummary || "Tout est dans le panier.";
  els.currentName.textContent = state.finished ? "Termine" : (state.currentName || "En attente");
  els.targetQty.textContent = state.currentTargetQty || "Choisis un produit";
  syncFilterButtons(state);

  const pageKey = [
    state.runId,
    state.currentIndex,
    state.status,
    state.sortMode,
    state.uOnly,
    (state.products || []).map(product => product.rank).join(".")
  ].join("|");
  if (pageKey !== lastPageKey) {
    productPage = 0;
    lastPageKey = pageKey;
  }

  calculateItemsPerPage();
  renderProducts(state);
}

function renderIngredientReview(state) {
  const ingredients = state.generatedIngredients || [];
  const isReviewing = state.llmStatus === "reviewing" && ingredients.length > 0;
  els.ingredientReview.hidden = !isReviewing;
  els.promptForm.hidden = isReviewing;

  if (!isReviewing) {
    els.ingredientList.innerHTML = "";
    return;
  }

  els.ingredientList.innerHTML = ingredients.map(ingredient => {
    const name = escapeHtml(ingredient.name || "Ingredient");
    const quantity = escapeHtml(ingredient.displayQuantity || "Quantite libre");
    const cartQuantity = Number(ingredient.cartQuantity || 1);
    const cartLabel = cartQuantity > 1 ? ` x${cartQuantity}` : "";

    return `
      <div class="ingredient-item">
        <strong>${name}${cartLabel}</strong>
        <span>${quantity}</span>
      </div>
    `;
  }).join("");
}

function renderProducts(state) {
  const products = state.products || [];
  const totalPages = Math.max(1, Math.ceil(products.length / itemsPerPage));
  productPage = Math.min(productPage, totalPages - 1);

  els.prevPageBtn.disabled = productPage <= 0 || state.finished;
  els.nextPageBtn.disabled = productPage >= totalPages - 1 || state.finished;
  els.prevPageBtn.hidden = products.length <= itemsPerPage || state.finished;
  els.nextPageBtn.hidden = products.length <= itemsPerPage || state.finished;

  if (state.finished) {
    els.products.innerHTML = "";
    lastProductsRenderKey = "";
    lastLoadingKey = "";
    return;
  }

  if (state.status === "loading_products" || state.status === "adding" || state.llmStatus === "generating") {
    const loadingKey = `${state.runId}|${state.currentIndex}|${state.status}`;
    if (loadingKey !== lastLoadingKey || els.products.children.length !== itemsPerPage) {
      lastLoadingKey = loadingKey;
      lastProductsRenderKey = "";
      renderProductSlots([], false);
    }
    return;
  }

  const canSelect = Boolean(state.canClick);
  const visible = products.slice(productPage * itemsPerPage, (productPage + 1) * itemsPerPage);
  const renderKey = [
    state.runId,
    state.currentIndex,
    state.status,
    productPage,
    canSelect,
    visible.map(productSignature).join("|")
  ].join("::");
  if (renderKey === lastProductsRenderKey) return;
  lastProductsRenderKey = renderKey;
  lastLoadingKey = "";

  if (!visible.length) {
    els.products.innerHTML = `
      <div class="empty-products">
        <strong>Aucun produit pour l'instant</strong>
        <span>Relance la recherche ou ajuste les filtres.</span>
      </div>
    `;
    return;
  }

  renderProductSlots(visible, canSelect);
}

function renderProductSlots(products, canSelect) {
  ensureProductSlots();
  els.products.classList.toggle("is-loading", !products.length);
  els.products.querySelectorAll("[data-rank]").forEach(button => {
    button.removeEventListener("click", handleProductClick);
  });

  Array.from(els.products.children).forEach((slot, index) => {
    const product = products[index];
    const previousKey = slot.dataset.productKey || "";
    const nextKey = product ? productSignature(product) : "";
    slot.dataset.productKey = nextKey;
    slot.style.setProperty("--i", String(index));

    if (!product) {
      slot.className = products.length ? "product empty-slot" : "product skeleton";
      slot.removeAttribute("data-rank");
      slot.disabled = true;
      slot.innerHTML = products.length ? "" : skeletonInnerHtml();
      return;
    }

    slot.className = "product";
    slot.dataset.rank = String(Number(product.rank));
    slot.disabled = !canSelect;
    if (nextKey !== previousKey) {
      slot.classList.add("is-filled");
      window.setTimeout(() => slot.classList.remove("is-filled"), 260);
    }
    slot.innerHTML = productCardInnerHtml(product);
    slot.addEventListener("click", handleProductClick);
  });
}

function ensureProductSlots() {
  if (els.products.children.length === itemsPerPage && !els.products.querySelector(".empty-products")) return;
  els.products.innerHTML = Array.from({ length: itemsPerPage }, (_, index) => `
    <button class="product skeleton" type="button" style="--i: ${index}" disabled>
      ${skeletonInnerHtml()}
    </button>
  `).join("");
}

function skeletonInnerHtml() {
  return `
      <span class="skeleton-image"></span>
      <span class="skeleton-line wide"></span>
      <span class="skeleton-line"></span>
      <span class="skeleton-price"></span>
  `;
}

function productCardInnerHtml(product) {
  const image = escapeAttr(product.imageUrl || "");
  const title = escapeHtml(product.title || "Produit sans nom");
  const price = escapeHtml(product.price || "");
  const unitPrice = escapeHtml(product.unitPrice || "");
  const brand = escapeHtml(product.brand || "");
  const rank = Number(product.rank);

  return `
      <span class="rank">${rank}</span>
      <span class="image-wrap">
        ${image ? `<img src="${image}" alt="${title}">` : `<span class="image-fallback"></span>`}
      </span>
      <span class="product-info">
        <strong>${title}</strong>
        <span>${brand || "Courses U"}</span>
      </span>
      <span class="numbers">
        <span class="price">${price}</span>
        <span class="unit-price">${unitPrice}</span>
      </span>
  `;
}

function calculateItemsPerPage() {
  itemsPerPage = 6;
}

function productSignature(product) {
  return [
    product.rank,
    product.title,
    product.brand,
    product.price,
    product.unitPrice,
    product.imageUrl
  ].map(value => String(value || "")).join("~");
}

function handleProductClick(event) {
  selectProduct(Number(event.currentTarget.dataset.rank));
}

function selectProduct(rank) {
  if (!latestState?.canClick) return;
  send({ type: "SELECT_PRODUCT", rank });
}

function setSortMode(sortMode) {
  send({ type: "SET_FILTERS", sortMode });
}

function toggleUOnly() {
  send({ type: "SET_FILTERS", uOnly: !latestState?.uOnly });
}

function changePage(direction) {
  const count = latestState?.products?.length || 0;
  const totalPages = Math.max(1, Math.ceil(count / itemsPerPage));
  productPage = Math.max(0, Math.min(totalPages - 1, productPage + direction));
  renderProducts(latestState || {});
}

function syncFilterButtons(state) {
  const sortButtons = [els.mostRelevantBtn, els.priceBtn, els.weightBtn];
  sortButtons.forEach(button => {
    button.classList.toggle("active", button.dataset.sort === state.sortMode);
  });
  els.uOnlyBtn.classList.toggle("active", Boolean(state.uOnly));
}

function showPromptLoading(isLoading) {
  els.promptStartBtn.disabled = isLoading;
  els.promptStartBtn.textContent = isLoading ? "Creation..." : "Creer la liste";
  els.welcomeView.classList.toggle("is-generating", isLoading);
}

function showError(message, welcome = false) {
  const primary = welcome ? els.welcomeErrorBox : els.errorBox;
  const secondary = welcome ? els.errorBox : els.welcomeErrorBox;
  primary.hidden = false;
  primary.textContent = message;
  secondary.hidden = true;
  secondary.textContent = "";
}

function hideError() {
  [els.errorBox, els.welcomeErrorBox].forEach(box => {
    box.hidden = true;
    box.textContent = "";
  });
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function escapeAttr(value) {
  return escapeHtml(value);
}

els.promptForm.addEventListener("submit", event => {
  event.preventDefault();
  startFromPrompt();
});
els.promptInput.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    startFromPrompt();
  }
});
els.startBtn.addEventListener("click", startRunFromJson);
els.confirmIngredientsBtn.addEventListener("click", () => {
  openCoursesUTabIfNeeded();
  send({ type: "CONFIRM_GENERATED" });
});
els.backBtn.addEventListener("click", () => send({ type: "BACK" }));
els.skipBtn.addEventListener("click", () => send({ type: "SKIP_CURRENT" }));
els.retryBtn.addEventListener("click", () => send({ type: "RETRY_SEARCH" }));
els.mostRelevantBtn.addEventListener("click", () => setSortMode("relevance"));
els.priceBtn.addEventListener("click", () => setSortMode("price"));
els.weightBtn.addEventListener("click", () => setSortMode("weight"));
els.uOnlyBtn.addEventListener("click", toggleUOnly);
els.prevPageBtn.addEventListener("click", () => changePage(-1));
els.nextPageBtn.addEventListener("click", () => changePage(1));
els.newRunBtn.addEventListener("click", () => send({ type: "RESET_APP" }));

window.addEventListener("resize", () => {
  if (!latestState || els.shopView.hidden) return;
  calculateItemsPerPage();
  renderProducts(latestState);
});

window.addEventListener("keydown", event => {
  if (event.target === els.promptInput || event.target === els.ingredientsInput) return;

  if (event.key === "ArrowLeft") {
    event.preventDefault();
    changePage(-1);
    return;
  }

  if (event.key === "ArrowRight") {
    event.preventDefault();
    changePage(1);
    return;
  }

  if (event.key === "Backspace") {
    event.preventDefault();
    send({ type: "SKIP_CURRENT" });
    return;
  }

  if (/^[1-9]$/.test(event.key)) {
    event.preventDefault();
    selectProduct(Number(event.key));
    return;
  }

  const key = event.key.toLowerCase();

  if (key === "r") {
    event.preventDefault();
    send({ type: "RETRY_SEARCH" });
    return;
  }

  if (key === "z") {
    event.preventDefault();
    send({ type: "BACK" });
    return;
  }

  if (key === "w") {
    event.preventDefault();
    setSortMode("weight");
    return;
  }

  if (key === "u") {
    event.preventDefault();
    toggleUOnly();
    return;
  }

  if (key === "m") {
    event.preventDefault();
    setSortMode("relevance");
    return;
  }

  if (key === "l") {
    event.preventDefault();
    setSortMode("price");
  }
});

connect();
