import asyncio
import json
import mimetypes
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal

import websockets

COURSES_U_CART_URL = "https://www.coursesu.com/panier"
COURSES_U_SEARCH_SORT = "ppu-low-to-high|asc"
COURSESU_WS_PORT = 3790
APP_WS_PORT = 3789
HTTP_PORT = 3788
MAX_PRODUCTS = 12
LM_STUDIO_URL = "http://100.113.214.89:1234/api/v1/chat"
# LM_STUDIO_URL = "http://localhost:1234/api/v1/chat"
LM_STUDIO_MODEL = "gemma-4-26b-a4b-it"
# LM_STUDIO_MODEL = "google/gemma-4-e2b"
ROOT_DIR = Path(__file__).parent
STATIC_DIR = ROOT_DIR / "static"

SORT_RULES = {
    "relevance": "",
    "price": "price-low-to-high|asc",
    "weight": "ppu-low-to-high|asc",
}

INGREDIENT_NAME_STOPWORDS = {
    "bio",
    "frais",
    "fraiche",
    "fraiches",
    "frais",
    "mur",
    "mure",
    "mures",
    "rape",
    "rapee",
    "rapees",
    "coupe",
    "coupee",
    "coupees",
    "hache",
    "hachee",
    "haches",
    "hachees",
    "surgeles",
    "surgele",
    "surgelee",
}

INGREDIENT_NAME_PHRASES = (
    "en conserve",
    "en bocal",
    "sous vide",
    "en barquette",
    "en sachet",
    "en paquet",
)

STATUS_LABELS = {
    "idle": "En attente",
    "loading_products": "Chargement des produits",
    "ready": "Pret",
    "adding": "Ajout au panier",
    "added": "Ajoute",
    "failed": "Erreur",
    "done": "Termine",
}

RunStatus = Literal[
    "idle",
    "loading_products",
    "ready",
    "adding",
    "added",
    "failed",
    "done",
]
LlmStatus = Literal["idle", "generating", "reviewing", "failed"]

PERSONAL_CHEF_SYSTEM_PROMPT = """Tu es un chef personnel pragmatique pour un assistant de courses francais.
A partir de la demande de l'utilisateur, deduis uniquement les ingredients a acheter.
L'utilisateur peut demande une recette spécifique: "banana bread", auquel cas il faut generer les ingredients de cette recette. ou il peut decrire ce qu'il veut cuisiner: "je veux faire une quiche lorraine", auquel cas il faut deviner les ingredients probables pour cette preparation.
Retourne les quantites exactement comme elles seraient ecrites dans une liste de recette.
Pour requete_recherche, utilise un nom d'ingredient principal, normalise en francais, adapte a une recherche Courses U.
Traduis les ingredients etrangers en francais.
Supprime les unites, quantites, marques, emballages, etats, instructions de preparation et adjectifs inutiles de requete_recherche."""

INGREDIENTS_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "ingredients_de_recette",
        "strict": True,
        "schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "IngredientsDeRecette",
            "type": "object",
            "required": ["recipeTitle", "ingredients"],
            "properties": {
                "recipeTitle": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Nom court de la recette ou du repas demande.",
                },
                "ingredients": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["quantite", "requete_recherche"],
                        "properties": {
                            "quantite": {
                                "type": ["string", "null"],
                                "description": (
                                    "La quantite exactement telle qu'elle est ecrite dans la recette. "
                                    "Retournez null si aucune quantite n'est fournie."
                                ),
                            },
                            "requete_recherche": {
                                "type": "string",
                                "minLength": 1,
                                "description": (
                                    "Nom de l'ingredient normalise en francais, adapte a une recherche sur "
                                    "un moteur de recherche ou un catalogue d'epicerie. Traduisez les noms "
                                    "d'ingredients etrangers vers le francais. Utilisez uniquement l'ingredient "
                                    "principal. Supprimez les quantites, les unites, les instructions de "
                                    "preparation et les descripteurs inutiles."
                                ),
                            },
                        },
                        "additionalProperties": False,
                    },
                }
            },
            "additionalProperties": False,
        },
    },
}


@dataclass
class BrowserClient:
    websocket: Any
    client_id: str
    page_url: str = ""
    connected_at: float = field(default_factory=time.time)


@dataclass
class AppState:
    ingredients: list[dict[str, Any]] = field(default_factory=list)
    current_idx: int = 0
    current_products: list[dict[str, Any]] = field(default_factory=list)
    status: RunStatus = "idle"
    run_id: str = ""
    expected_url: str = ""
    expected_query: str = ""
    last_error: str = ""
    last_added: dict[str, Any] | None = None
    skipped: list[dict[str, Any]] = field(default_factory=list)
    selected_rank: int | None = None
    sort_mode: str = "weight"
    u_only: bool = False
    active_client_id: str | None = None
    connected_clients: dict[str, BrowserClient] = field(default_factory=dict)
    ambiguous_client: bool = False
    llm_status: LlmStatus = "idle"
    recipe_title: str = ""
    recipe_summary: str = ""
    generated_ingredients: list[dict[str, Any]] = field(default_factory=list)
    products_signature: str = ""

    @property
    def total(self) -> int:
        return len(self.ingredients)

    @property
    def current_ingredient(self) -> dict[str, Any] | None:
        if 0 <= self.current_idx < len(self.ingredients):
            return self.ingredients[self.current_idx]
        return None

    @property
    def connected(self) -> bool:
        return bool(self.active_client_id and self.active_client_id in self.connected_clients)

    @property
    def can_send_browser_command(self) -> bool:
        return self.connected and not self.ambiguous_client

    def reset_run(self, ingredients: list[dict[str, Any]]) -> None:
        self.ingredients = [normalize_ingredient(item) for item in ingredients]
        self.current_idx = 0
        self.current_products = []
        self.status = "idle"
        self.run_id = uuid.uuid4().hex
        self.expected_url = ""
        self.expected_query = ""
        self.last_error = ""
        self.last_added = None
        self.skipped = []
        self.selected_rank = None
        self.products_signature = ""

    def search_url_for_current(self) -> str:
        ingredient = self.current_ingredient
        if not ingredient:
            return COURSES_U_CART_URL
        return build_search_url(ingredient["name"], self.sort_mode, self.u_only)

    def command_context(self) -> dict[str, Any]:
        return {
            "runId": self.run_id,
            "ingredientIndex": self.current_idx,
            "query": self.expected_query,
            "expectedUrl": self.expected_url,
        }

    def snapshot(self) -> dict[str, Any]:
        ingredient = self.current_ingredient or {}
        if self.ambiguous_client:
            connection_label = "Plusieurs onglets Courses U connectes"
        elif self.connected:
            connection_label = "Courses U connecte"
        else:
            connection_label = "En attente de l'onglet Courses U"

        return {
            "type": "STATE",
            "runId": self.run_id,
            "status": self.status,
            "statusLabel": STATUS_LABELS.get(self.status, self.status),
            "connectionLabel": connection_label,
            "coursesuConnected": self.connected,
            "multipleCoursesuTabs": self.ambiguous_client,
            "canClick": self.status == "ready" and self.can_send_browser_command,
            "currentIndex": self.current_idx,
            "total": self.total,
            "currentName": ingredient.get("name", "Termine"),
            "currentTargetQty": ingredient.get("displayQuantity", ""),
            "sortMode": self.sort_mode,
            "uOnly": self.u_only,
            "products": list(self.current_products),
            "lastError": self.last_error,
            "lastAddedTitle": (self.last_added or {}).get("title", ""),
            "finished": self.status == "done",
            "expectedUrl": self.expected_url,
            "skippedCount": len(self.skipped),
            "llmStatus": self.llm_status,
            "recipeTitle": self.recipe_title,
            "recipeSummary": self.recipe_summary,
            "generatedIngredients": list(self.generated_ingredients),
        }

    def is_matching_message(self, data: dict[str, Any]) -> bool:
        if not self.run_id:
            return False

        page_url = data.get("pageUrl") or data.get("url") or ""
        if data.get("type") == "PRODUCTS" and not is_search_page_url(page_url):
            return False

        has_matching_context = (
            data.get("runId") == self.run_id
            and data.get("ingredientIndex") == self.current_idx
        )
        if has_matching_context:
            return True

        if not has_matching_context:
            page_query = search_query_from_url(page_url)
            if normalize_search_text(page_query) != normalize_search_text(self.expected_query):
                return False

        query = data.get("query")
        return not query or normalize_search_text(query) == normalize_search_text(self.expected_query)

    def receive_products(self, data: dict[str, Any]) -> bool:
        if not self.is_matching_message(data):
            return False
        products = data.get("products") or []
        normalized_products = [normalize_product(product) for product in products[:MAX_PRODUCTS]]
        signature = products_signature(normalized_products)
        if signature == self.products_signature and self.status == ("ready" if normalized_products else "failed"):
            return False
        self.products_signature = signature
        self.current_products = normalized_products
        self.status = "ready" if self.current_products else "failed"
        self.last_error = "" if self.current_products else "Aucun produit trouve pour cette recherche."
        return True

    def start_adding(self, rank: int) -> None:
        self.status = "adding"
        self.selected_rank = rank
        self.last_error = ""

    def receive_add_success(self, data: dict[str, Any]) -> bool:
        if not self.is_matching_message(data):
            return False
        product = data.get("product") or {}
        self.last_added = product
        self.status = "added"
        self.last_error = ""
        self.current_idx += 1
        self.current_products = []
        self.products_signature = ""
        self.selected_rank = None
        return True

    def receive_error(self, data: dict[str, Any]) -> bool:
        if self.run_id and data.get("runId") and not self.is_matching_message(data):
            return False
        self.status = "failed"
        self.last_error = data.get("error") or "La passerelle Courses U a signale une erreur inconnue."
        self.selected_rank = None
        return True

    def skip_current(self) -> None:
        ingredient = self.current_ingredient
        if ingredient:
            self.skipped.append({"index": self.current_idx, **ingredient})
        self.current_idx += 1
        self.current_products = []
        self.products_signature = ""
        self.last_error = ""
        self.selected_rank = None


state = AppState()
state_lock = threading.Lock()
app_clients: set[Any] = set()


def reset_app_state() -> None:
    state.reset_run([])
    state.llm_status = "idle"
    state.recipe_title = ""
    state.recipe_summary = ""
    state.generated_ingredients = []
    state.last_error = ""


def build_search_url(query: str, sort_mode: str = "weight", u_only: bool = False) -> str:
    encoded_query = urllib.parse.quote_plus(query)
    params = [f"q={encoded_query}"]
    if u_only:
        params.append("prefn1=UGC_marketingCode")
        params.append(f"prefv1={urllib.parse.quote_plus('Nos Marques U')}")
    sort_rule = SORT_RULES.get(sort_mode, SORT_RULES["weight"])
    if sort_rule:
        params.append(f"srule={urllib.parse.quote(sort_rule, safe='')}")
    return f"https://www.coursesu.com/recherche?{'&'.join(params)}"


def urls_match(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return left.rstrip("/") == right.rstrip("/")


def search_query_from_url(url: str) -> str:
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(url)
        return urllib.parse.parse_qs(parsed.query).get("q", [""])[0]
    except ValueError:
        return ""


def normalize_search_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "")
    ascii_value = "".join(char for char in normalized if not unicodedata.combining(char))
    return " ".join(ascii_value.lower().split())


def is_search_page_url(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urllib.parse.urlparse(url)
        return parsed.path.rstrip("/") == "/recherche"
    except ValueError:
        return False


def normalize_ingredient(item: dict[str, Any]) -> dict[str, Any]:
    name = normalize_ingredient_name(str(item.get("name") or item.get("requete_recherche") or ""))
    display_quantity = str(item.get("displayQuantity") or item.get("display_quantity") or item.get("quantite") or "").strip()
    try:
        cart_quantity = int(item.get("cartQuantity") or item.get("cart_quantity") or 1)
    except (TypeError, ValueError):
        cart_quantity = 1
    return {
        "name": name,
        "displayQuantity": display_quantity,
        "cartQuantity": max(1, cart_quantity),
    }


def normalize_ingredient_name(name: str) -> str:
    value = " ".join(name.strip().lower().split())
    for phrase in INGREDIENT_NAME_PHRASES:
        value = value.replace(phrase, " ")
    words = [word for word in value.split() if word not in INGREDIENT_NAME_STOPWORDS]
    return " ".join(words).strip()


def extract_json_object(content: str) -> dict[str, Any]:
    try:
        decoded = json.loads(content)
    except json.JSONDecodeError:
        start = content.find("{")
        end = content.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("Le chef local n'a renvoye aucun objet JSON.") from None
        try:
            decoded = json.loads(content[start : end + 1])
        except json.JSONDecodeError as error:
            raise ValueError(f"Le chef local a renvoye un JSON invalide : {error.msg}.") from None

    if not isinstance(decoded, dict):
        raise ValueError("La reponse du chef local doit etre un objet JSON.")
    return decoded


def parse_recipe_response(content: str) -> dict[str, Any]:
    recipe = extract_json_object(content)
    ingredients = recipe.get("ingredients")
    if not isinstance(ingredients, list):
        raise ValueError("La reponse du chef local doit contenir un tableau ingredients.")

    normalized = [normalize_ingredient(item) for item in ingredients if isinstance(item, dict)]
    normalized = [item for item in normalized if item["name"]]
    if not normalized:
        raise ValueError("Le chef local n'a renvoye aucun ingredient exploitable.")

    return {
        "recipeTitle": str(recipe.get("recipeTitle") or "Ingredients generes").strip(),
        "servings": recipe.get("servings") or "",
        "summary": str(recipe.get("summary") or "").strip(),
        "ingredients": normalized,
    }


def extract_lm_studio_content(completion: dict[str, Any]) -> str:
    try:
        return str(completion["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError):
        pass

    output = completion.get("output")
    if isinstance(output, str):
        return output
    if isinstance(output, dict):
        content = output.get("content") or output.get("text")
        if isinstance(content, str):
            return content
    if isinstance(output, list):
        parts: list[str] = []
        for item in output:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                content = item.get("content") or item.get("text")
                if isinstance(content, str):
                    parts.append(content)
        if parts:
            return "".join(parts)

    for key in ("content", "text", "message"):
        value = completion.get(key)
        if isinstance(value, str):
            return value

    raise ValueError("LM Studio a renvoye une reponse de conversation inattendue.")


def generate_recipe_from_prompt(query: str) -> dict[str, Any]:
    schema = INGREDIENTS_RESPONSE_FORMAT["json_schema"]["schema"]
    prompt = (
        f"{PERSONAL_CHEF_SYSTEM_PROMPT}\n\n"
        "Reponds uniquement avec un objet JSON valide, sans texte autour ni Markdown. "
        "L'objet doit respecter exactement ce schema JSON :\n"
        f"{json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}\n\n"
        f"Demande utilisateur : {query}"
    )
    payload = {
        "model": LM_STUDIO_MODEL,
        "input": prompt,
        "temperature": 0.35,
    }
    request = urllib.request.Request(
        LM_STUDIO_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace").strip()
        message = f"LM Studio a refuse la requete avec le code HTTP {error.code}"
        if detail:
            message = f"{message}: {detail}"
        raise RuntimeError(message) from error
    except OSError as error:
        raise RuntimeError(f"Impossible de joindre LM Studio a l'adresse {LM_STUDIO_URL} : {error}") from error

    try:
        completion = json.loads(raw)
        content = extract_lm_studio_content(completion)
    except (ValueError, json.JSONDecodeError) as error:
        raise ValueError("LM Studio a renvoye une reponse de conversation inattendue.") from error
    return parse_recipe_response(str(content))


def normalize_product(product: dict[str, Any]) -> dict[str, Any]:
    title = product.get("title") or "Produit sans nom"
    brand = product.get("brand") or ""
    unit_price = product.get("unitPrice") or ""
    promotion = product.get("promotion") or ""
    rating = product.get("rating") or ""
    details = " | ".join(str(value) for value in [brand, unit_price, promotion, rating] if value)
    return {
        **product,
        "title": title,
        "brand": brand,
        "price": product.get("price") or "",
        "unitPrice": unit_price,
        "imageUrl": product.get("imageUrl") or "",
        "details": details,
    }


def products_signature(products: list[dict[str, Any]]) -> str:
    stable_products = [
        {
            "rank": product.get("rank"),
            "title": product.get("title"),
            "brand": product.get("brand"),
            "price": product.get("price"),
            "unitPrice": product.get("unitPrice"),
            "imageUrl": product.get("imageUrl"),
        }
        for product in products
    ]
    return json.dumps(stable_products, sort_keys=True, ensure_ascii=False)


def next_navigation_command() -> dict[str, Any] | None:
    if state.current_idx >= state.total:
        state.status = "done"
        state.expected_url = COURSES_U_CART_URL
        state.expected_query = ""
        return {"type": "NAVIGATE", "url": COURSES_U_CART_URL, **state.command_context()}

    ingredient = state.current_ingredient
    if not ingredient:
        return None

    state.status = "loading_products"
    state.current_products = []
    state.expected_query = ingredient["name"]
    state.expected_url = state.search_url_for_current()
    return {"type": "NAVIGATE", "url": state.expected_url, **state.command_context()}


def command_for_ready(page_url: str) -> dict[str, Any] | None:
    if not state.total or state.status == "done":
        return None
    if not state.expected_url:
        return next_navigation_command()
    if urls_match(page_url, state.expected_url):
        return {"type": "GET_PRODUCTS", **state.command_context()}
    return {"type": "NAVIGATE", "url": state.expected_url, **state.command_context()}


def active_coursesu_websocket() -> Any | None:
    client = state.connected_clients.get(state.active_client_id or "")
    if not client or not state.can_send_browser_command:
        return None
    return client.websocket


async def send_coursesu_command(command: dict[str, Any] | None) -> bool:
    if not command:
        return False
    with state_lock:
        websocket = active_coursesu_websocket()
    if not websocket:
        return False
    await websocket.send(json.dumps(command))
    return True


async def broadcast_state() -> None:
    with state_lock:
        payload = json.dumps(state.snapshot())
    stale_clients = []
    for websocket in list(app_clients):
        try:
            await websocket.send(payload)
        except Exception:
            stale_clients.append(websocket)
    for websocket in stale_clients:
        app_clients.discard(websocket)


async def start_run(ingredients: list[dict[str, Any]], recipe: dict[str, Any] | None = None) -> None:
    with state_lock:
        valid_ingredients = [normalize_ingredient(item) for item in ingredients]
        valid_ingredients = [item for item in valid_ingredients if item["name"]]
        state.reset_run(valid_ingredients)
        state.llm_status = "idle"
        state.recipe_title = str((recipe or {}).get("recipeTitle") or "").strip()
        state.recipe_summary = str((recipe or {}).get("summary") or "").strip()
        state.generated_ingredients = list(valid_ingredients) if recipe else []
        command = next_navigation_command() if valid_ingredients else None
        if not valid_ingredients:
            state.last_error = "Ajoute au moins un ingredient avec un nom."
    await send_coursesu_command(command)
    await broadcast_state()


async def start_from_prompt(query: str) -> None:
    query = query.strip()
    if not query:
        with state_lock:
            state.llm_status = "failed"
            state.last_error = "Decris d'abord ce que tu veux cuisiner."
        await broadcast_state()
        return

    with state_lock:
        state.llm_status = "generating"
        state.last_error = ""
        state.current_products = []
        state.generated_ingredients = []
    await broadcast_state()

    try:
        recipe = await asyncio.to_thread(generate_recipe_from_prompt, query)
    except (RuntimeError, ValueError) as error:
        with state_lock:
            state.llm_status = "failed"
            state.last_error = str(error)
        await broadcast_state()
        return

    with state_lock:
        state.llm_status = "reviewing"
        state.recipe_title = recipe["recipeTitle"]
        state.recipe_summary = recipe["summary"]
        state.generated_ingredients = list(recipe["ingredients"])
        state.last_error = ""
    await broadcast_state()


async def confirm_generated_ingredients() -> None:
    with state_lock:
        ingredients = list(state.generated_ingredients)
        recipe = {
            "recipeTitle": state.recipe_title,
            "summary": state.recipe_summary,
        }
    await start_run(ingredients, recipe)


async def reset_app() -> None:
    with state_lock:
        reset_app_state()
    await broadcast_state()


async def select_product(rank: int) -> None:
    command = None
    with state_lock:
        if state.status != "ready":
            state.last_error = "Les produits ne sont pas encore prets."
        elif not state.can_send_browser_command:
            state.status = "failed"
            state.last_error = "Connecte exactement un onglet Courses U avant de choisir un produit."
        else:
            ingredient = state.current_ingredient or {}
            quantity = int(ingredient.get("cartQuantity") or 1)
            state.start_adding(rank)
            command = {
                "type": "CLICK_ADD_TO_CART",
                "rank": rank,
                "quantity": quantity,
                **state.command_context(),
            }
    sent = await send_coursesu_command(command)
    if command and not sent:
        with state_lock:
            state.status = "failed"
            state.last_error = "Impossible d'envoyer l'ajout au panier a l'onglet Courses U."
    await broadcast_state()


async def skip_current() -> None:
    with state_lock:
        state.skip_current()
        command = next_navigation_command()
    await send_coursesu_command(command)
    await broadcast_state()


async def back_to_previous() -> None:
    with state_lock:
        if state.current_idx > 0:
            state.current_idx -= 1
        state.last_error = ""
        command = next_navigation_command()
    await send_coursesu_command(command)
    await broadcast_state()


async def retry_current_search() -> None:
    with state_lock:
        command = next_navigation_command()
    await send_coursesu_command(command)
    await broadcast_state()


async def refresh_products() -> None:
    with state_lock:
        command = {"type": "GET_PRODUCTS", **state.command_context()}
    await send_coursesu_command(command)
    await broadcast_state()


async def highlight_products() -> None:
    with state_lock:
        command = {"type": "HIGHLIGHT_PRODUCTS", **state.command_context()}
    await send_coursesu_command(command)
    await broadcast_state()


async def set_filters(sort_mode: str | None = None, u_only: bool | None = None) -> None:
    with state_lock:
        if sort_mode in SORT_RULES:
            state.sort_mode = sort_mode
        if u_only is not None:
            state.u_only = bool(u_only)
        state.last_error = ""
        command = next_navigation_command() if state.current_ingredient else None
    await send_coursesu_command(command)
    await broadcast_state()


async def handle_app_message(message: dict[str, Any]) -> None:
    message_type = message.get("type")
    if message_type == "START_RUN":
        await start_run(message.get("ingredients") or [])
    elif message_type == "START_FROM_PROMPT":
        await start_from_prompt(str(message.get("query") or ""))
    elif message_type == "CONFIRM_GENERATED":
        await confirm_generated_ingredients()
    elif message_type == "RESET_APP":
        await reset_app()
    elif message_type == "SELECT_PRODUCT":
        await select_product(int(message.get("rank") or 0))
    elif message_type == "SKIP_CURRENT":
        await skip_current()
    elif message_type == "BACK":
        await back_to_previous()
    elif message_type == "RETRY_SEARCH":
        await retry_current_search()
    elif message_type == "REFRESH_PRODUCTS":
        await refresh_products()
    elif message_type == "HIGHLIGHT_PRODUCTS":
        await highlight_products()
    elif message_type == "SET_FILTERS":
        await set_filters(message.get("sortMode"), message.get("uOnly"))
    elif message_type == "GET_STATE":
        await broadcast_state()


async def app_ws_handler(websocket):
    app_clients.add(websocket)
    await broadcast_state()
    try:
        async for raw_message in websocket:
            try:
                message = json.loads(raw_message)
            except json.JSONDecodeError:
                continue
            await handle_app_message(message)
    finally:
        app_clients.discard(websocket)


async def coursesu_ws_handler(websocket):
    client_id = uuid.uuid4().hex
    with state_lock:
        state.connected_clients[client_id] = BrowserClient(websocket=websocket, client_id=client_id)
        state.active_client_id = client_id
        state.ambiguous_client = len(state.connected_clients) > 1
    print(f"[CoursesU WS] connected {client_id}")
    await broadcast_state()

    try:
        async for raw_message in websocket:
            try:
                data = json.loads(raw_message)
            except json.JSONDecodeError:
                print(f"[CoursesU WS] invalid JSON: {raw_message}")
                continue

            commands: list[dict[str, Any]] = []
            with state_lock:
                client = state.connected_clients.get(client_id)
                if client:
                    client.page_url = data.get("pageUrl") or data.get("url") or client.page_url

                message_type = data.get("type")
                if message_type == "PRODUCTS":
                    accepted = state.receive_products(data)
                    print(
                        "[CoursesU WS] PRODUCTS "
                        f"accepted={accepted} "
                        f"count={len(data.get('products') or [])} "
                        f"runId={data.get('runId')} "
                        f"ingredientIndex={data.get('ingredientIndex')} "
                        f"query={data.get('query')} "
                        f"pageUrl={data.get('pageUrl')}"
                    )
                elif message_type == "CLICKED_ADD_TO_CART":
                    accepted = state.receive_add_success(data)
                    print(f"[CoursesU WS] ADD accepted={accepted} rank={data.get('rank')}")
                    if accepted:
                        command = next_navigation_command()
                        if command:
                            commands.append(command)
                elif message_type == "ERROR":
                    accepted = state.receive_error(data)
                    print(f"[CoursesU WS] ERROR accepted={accepted}: {data.get('error')}")
                elif message_type == "READY":
                    print(f"[CoursesU WS] READY {client_id}")
                    command = command_for_ready(data.get("pageUrl") or data.get("url") or "")
                    if command:
                        commands.append(command)
                elif message_type in {"URL_CHANGED", "HIGHLIGHTED_PRODUCTS"}:
                    print(f"[CoursesU WS] {message_type}")

            for command in commands:
                await send_coursesu_command(command)
            await broadcast_state()

    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        with state_lock:
            state.connected_clients.pop(client_id, None)
            if state.active_client_id == client_id:
                state.active_client_id = next(iter(state.connected_clients), None)
            state.ambiguous_client = len(state.connected_clients) > 1
        print(f"[CoursesU WS] disconnected {client_id}")
        await broadcast_state()


class StaticHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def do_GET(self):
        if self.path == "/":
            self.path = "/index.html"
        return super().do_GET()

    def log_message(self, format, *args):
        print(f"[HTTP] {format % args}")


def start_http_server() -> ThreadingHTTPServer:
    mimetypes.add_type("application/javascript", ".js")
    server = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), StaticHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


async def main() -> None:
    if not STATIC_DIR.exists():
        raise RuntimeError(f"Missing static directory: {STATIC_DIR}")

    http_server = start_http_server()
    print(f"[HTTP] frontend: http://127.0.0.1:{HTTP_PORT}")
    print(f"[App WS] ws://127.0.0.1:{APP_WS_PORT}")
    print(f"[CoursesU WS] ws://127.0.0.1:{COURSESU_WS_PORT}")

    try:
        async with (
            websockets.serve(app_ws_handler, "127.0.0.1", APP_WS_PORT),
            websockets.serve(coursesu_ws_handler, "127.0.0.1", COURSESU_WS_PORT),
        ):
            await asyncio.Future()
    finally:
        http_server.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
