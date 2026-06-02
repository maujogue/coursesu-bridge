import unittest
from unittest.mock import patch

from main import (
    AppState,
    COURSES_U_CART_URL,
    LM_STUDIO_URL,
    LM_STUDIO_MODEL,
    build_search_url,
    command_for_ready,
    confirm_generated_ingredients,
    generate_recipe_from_prompt,
    parse_recipe_response,
    normalize_ingredient,
    next_navigation_command,
    start_from_prompt,
    state,
)


def ingredient(name="lait", display_quantity="1 L", cart_quantity=1):
    return {
        "name": name,
        "displayQuantity": display_quantity,
        "cartQuantity": cart_quantity,
    }


class AppStateTest(unittest.TestCase):
    def test_build_search_url_encodes_query_and_sort(self):
        url = build_search_url("pate brisee")

        self.assertEqual(
            url,
            "https://www.coursesu.com/recherche?q=pate+brisee&srule=ppu-low-to-high%7Casc",
        )

    def test_build_search_url_supports_relevance(self):
        self.assertEqual(
            build_search_url("beurre", "relevance"),
            "https://www.coursesu.com/recherche?q=beurre",
        )

    def test_build_search_url_supports_price_low_to_high(self):
        self.assertEqual(
            build_search_url("beurre", "price"),
            "https://www.coursesu.com/recherche?q=beurre&srule=price-low-to-high%7Casc",
        )

    def test_build_search_url_supports_produits_u_with_weight_sort(self):
        self.assertEqual(
            build_search_url("beurre", "weight", True),
            "https://www.coursesu.com/recherche?q=beurre&prefn1=UGC_marketingCode&prefv1=Nos+Marques+U&srule=ppu-low-to-high%7Casc",
        )

    def test_normalize_ingredient_accepts_minimal_json_shape(self):
        item = normalize_ingredient({"name": " beurre ", "displayQuantity": "250 g"})

        self.assertEqual(item["name"], "beurre")
        self.assertEqual(item["displayQuantity"], "250 g")
        self.assertEqual(item["cartQuantity"], 1)

    def test_normalize_ingredient_defaults_bad_cart_quantity(self):
        item = normalize_ingredient({"name": "lait", "cartQuantity": "bad"})

        self.assertEqual(item["cartQuantity"], 1)

    def test_normalize_ingredient_keeps_raw_ingredient_name(self):
        item = normalize_ingredient({"name": " Tomate mure en barquette ", "displayQuantity": "4"})

        self.assertEqual(item["name"], "tomate")

    def test_normalize_ingredient_accepts_french_schema_shape(self):
        item = normalize_ingredient({"requete_recherche": " Oignons haches ", "quantite": "2 moyens"})

        self.assertEqual(item["name"], "oignons")
        self.assertEqual(item["displayQuantity"], "2 moyens")
        self.assertEqual(item["cartQuantity"], 1)

    def test_parse_recipe_response_accepts_structured_json(self):
        recipe = parse_recipe_response(
            """
            {
              "ingredients": [
                {"quantite": "1", "requete_recherche": "pate brisee"},
                {"quantite": "4", "requete_recherche": "oeufs"}
              ]
            }
            """
        )

        self.assertEqual(recipe["recipeTitle"], "Ingredients generes")
        self.assertEqual(recipe["ingredients"][0]["name"], "pate brisee")
        self.assertEqual(recipe["ingredients"][1]["displayQuantity"], "4")

    def test_parse_recipe_response_extracts_json_from_extra_prose(self):
        recipe = parse_recipe_response(
            'Voici la recette : {"recipeTitle":"Soupe","ingredients":[{"name":"carottes","cartQuantity":"bad"}]}'
        )

        self.assertEqual(recipe["recipeTitle"], "Soupe")
        self.assertEqual(recipe["ingredients"], [{"name": "carottes", "displayQuantity": "", "cartQuantity": 1}])

    def test_parse_recipe_response_requires_usable_ingredients(self):
        with self.assertRaisesRegex(ValueError, "ingredient exploitable"):
            parse_recipe_response('{"recipeTitle":"Vide","ingredients":[]}')

    def test_receive_products_accepts_only_current_run_and_ingredient(self):
        run = AppState()
        run.reset_run([ingredient("lait"), ingredient("beurre")])
        run.status = "loading_products"
        run.expected_query = "lait"
        run.expected_url = build_search_url("lait")

        stale = {
            "type": "PRODUCTS",
            "runId": run.run_id,
            "ingredientIndex": 1,
            "query": "beurre",
            "products": [{"rank": 1, "title": "Mauvais"}],
        }
        current = {
            "type": "PRODUCTS",
            "runId": run.run_id,
            "ingredientIndex": 0,
            "query": "lait",
            "pageUrl": build_search_url("lait"),
            "products": [{"rank": 1, "title": "Lait"}],
        }

        self.assertFalse(run.receive_products(stale))
        self.assertEqual(run.current_products, [])
        self.assertTrue(run.receive_products(current))
        self.assertEqual(run.status, "ready")
        self.assertEqual(run.current_products[0]["rank"], 1)
        self.assertEqual(run.current_products[0]["title"], "Lait")
        self.assertEqual(run.current_products[0]["details"], "")

    def test_receive_products_accepts_matching_context_even_with_accented_query(self):
        run = AppState()
        run.reset_run([ingredient("pate brisee")])
        run.status = "loading_products"
        run.expected_query = "pate brisee"
        run.expected_url = build_search_url("pate brisee")

        accepted = run.receive_products(
            {
                "type": "PRODUCTS",
                "runId": run.run_id,
                "ingredientIndex": 0,
                "query": "pâte brisée",
                "pageUrl": build_search_url("pâte brisée"),
                "products": [{"rank": 1, "title": "Pate"}],
            }
        )

        self.assertTrue(accepted)
        self.assertEqual(run.status, "ready")

    def test_receive_products_accepts_accent_insensitive_page_query(self):
        run = AppState()
        run.reset_run([ingredient("pate brisee")])
        run.status = "loading_products"
        run.expected_query = "pate brisee"
        run.expected_url = build_search_url("pate brisee")

        accepted = run.receive_products(
            {
                "type": "PRODUCTS",
                "pageUrl": build_search_url("pâte brisée"),
                "products": [{"rank": 1, "title": "Pate"}],
            }
        )

        self.assertTrue(accepted)
        self.assertEqual(run.status, "ready")

    def test_add_success_advances_without_finishing_until_next_navigation(self):
        run = AppState()
        run.reset_run([ingredient("lait"), ingredient("beurre")])
        run.status = "adding"
        run.expected_query = "lait"
        run.expected_url = build_search_url("lait")

        accepted = run.receive_add_success(
            {
                "type": "CLICKED_ADD_TO_CART",
                "runId": run.run_id,
                "ingredientIndex": 0,
                "query": "lait",
                "rank": 1,
                "product": {"title": "Lait"},
            }
        )

        self.assertTrue(accepted)
        self.assertEqual(run.current_idx, 1)
        self.assertEqual(run.status, "added")
        self.assertEqual(run.last_added, {"title": "Lait"})

    def test_error_sets_failed_state_for_matching_message(self):
        run = AppState()
        run.reset_run([ingredient("lait")])
        run.expected_query = "lait"

        accepted = run.receive_error(
            {
                "type": "ERROR",
                "runId": run.run_id,
                "ingredientIndex": 0,
                "query": "lait",
                "error": "Bouton panier introuvable",
            }
        )

        self.assertTrue(accepted)
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.last_error, "Bouton panier introuvable")

    def test_skip_current_records_skip_and_advances(self):
        run = AppState()
        run.reset_run([ingredient("lait"), ingredient("beurre")])

        run.skip_current()

        self.assertEqual(run.current_idx, 1)
        self.assertEqual(run.skipped, [{"index": 0, **ingredient("lait")}])

    def test_next_navigation_command_goes_to_cart_when_done(self):
        state.reset_run([ingredient("lait")])
        state.current_idx = 1

        command = next_navigation_command()

        self.assertEqual(command["type"], "NAVIGATE")
        self.assertEqual(command["url"], COURSES_U_CART_URL)
        self.assertEqual(state.status, "done")

    def test_ready_on_expected_url_fetches_products_instead_of_navigating(self):
        state.reset_run([ingredient("beurre")])
        next_navigation_command()

        command = command_for_ready(build_search_url("beurre"))

        self.assertEqual(command["type"], "GET_PRODUCTS")
        self.assertEqual(command["query"], "beurre")

    def test_ready_on_wrong_url_navigates_to_expected_search(self):
        state.reset_run([ingredient("beurre")])
        next_navigation_command()

        command = command_for_ready("https://www.coursesu.com/")

        self.assertEqual(command["type"], "NAVIGATE")
        self.assertEqual(command["url"], build_search_url("beurre"))

    def test_products_with_matching_page_query_are_accepted_without_context(self):
        run = AppState()
        run.reset_run([ingredient("beurre")])
        run.status = "loading_products"
        run.expected_query = "beurre"
        run.expected_url = build_search_url("beurre")

        accepted = run.receive_products(
            {
                "type": "PRODUCTS",
                "pageUrl": build_search_url("beurre"),
                "products": [{"rank": 1, "title": "Beurre"}],
            }
        )

        self.assertTrue(accepted)
        self.assertEqual(run.status, "ready")
        self.assertEqual(run.current_products[0]["title"], "Beurre")

    def test_products_from_non_search_page_are_rejected(self):
        run = AppState()
        run.reset_run([ingredient("beurre")])
        run.status = "ready"
        run.expected_query = "beurre"
        run.expected_url = build_search_url("beurre")
        run.current_products = [{"rank": 1, "title": "Garde-moi", "details": ""}]

        accepted = run.receive_products(
            {
                "type": "PRODUCTS",
                "runId": run.run_id,
                "ingredientIndex": 0,
                "query": "beurre",
                "pageUrl": "https://www.coursesu.com/on/demandware.store/Sites-DigitalU-Site/fr_FR/Login-OAuthSilentReentryForgerock",
                "products": [],
            }
        )

        self.assertFalse(accepted)
        self.assertEqual(run.current_products[0]["title"], "Garde-moi")

    def test_start_from_prompt_sets_failure_when_lm_studio_is_unavailable(self):
        state.reset_run([])
        with patch("main.generate_recipe_from_prompt", side_effect=RuntimeError("Impossible de joindre LM Studio")):
            import asyncio

            asyncio.run(start_from_prompt("dinner"))

        self.assertEqual(state.llm_status, "failed")
        self.assertEqual(state.last_error, "Impossible de joindre LM Studio")

    def test_start_from_prompt_waits_for_user_review(self):
        state.reset_run([])
        with patch(
            "main.generate_recipe_from_prompt",
            return_value={
                "recipeTitle": "Ingredients generes",
                "summary": "",
                "ingredients": [ingredient("riz", "250 g")],
            },
        ):
            import asyncio

            asyncio.run(start_from_prompt("dinner"))

        self.assertEqual(state.llm_status, "reviewing")
        self.assertEqual(state.total, 0)
        self.assertEqual(state.generated_ingredients, [ingredient("riz", "250 g")])

    def test_confirm_generated_ingredients_starts_run(self):
        state.reset_run([])
        state.llm_status = "reviewing"
        state.generated_ingredients = [ingredient("riz", "250 g")]

        import asyncio

        asyncio.run(confirm_generated_ingredients())

        self.assertEqual(state.llm_status, "idle")
        self.assertEqual(state.total, 1)
        self.assertEqual(state.current_ingredient["name"], "riz")

    def test_generate_recipe_from_prompt_sends_schema_prompt_without_response_format(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self):
                return (
                    b'{"choices":[{"message":{"content":"{\\"ingredients\\":[{\\"quantite\\":\\"1 L\\",'
                    b'\\"requete_recherche\\":\\"lait\\"}]}"}}]}'
                )

        captured = {}

        def fake_urlopen(request, timeout):
            captured["url"] = request.full_url
            captured["payload"] = request.data.decode("utf-8")
            captured["timeout"] = timeout
            return FakeResponse()

        with patch("urllib.request.urlopen", fake_urlopen):
            recipe = generate_recipe_from_prompt("crepes")

        payload = __import__("json").loads(captured["payload"])
        self.assertEqual(captured["url"], LM_STUDIO_URL)
        self.assertEqual(LM_STUDIO_URL, "http://100.113.214.89:1234/api/v1/chat")
        self.assertEqual(payload["model"], LM_STUDIO_MODEL)
        self.assertEqual(LM_STUDIO_MODEL, "gemma-4-26b-a4b-it")
        self.assertIn("input", payload)
        self.assertNotIn("messages", payload)
        self.assertNotIn("response_format", payload)
        self.assertIn("schema JSON", payload["input"])
        self.assertIn("requete_recherche", payload["input"])
        self.assertEqual(recipe["ingredients"], [ingredient("lait", "1 L")])

    def test_generate_recipe_from_prompt_accepts_api_chat_output_response(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self):
                return b'{"output":"{\\"ingredients\\":[{\\"quantite\\":null,\\"requete_recherche\\":\\"riz\\"}]}"}'

        with patch("urllib.request.urlopen", lambda *_args, **_kwargs: FakeResponse()):
            recipe = generate_recipe_from_prompt("riz")

        self.assertEqual(recipe["ingredients"], [ingredient("riz", "")])


if __name__ == "__main__":
    unittest.main()
