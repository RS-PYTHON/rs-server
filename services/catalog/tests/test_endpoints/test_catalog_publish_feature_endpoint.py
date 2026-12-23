# Copyright 2023-2026 Airbus, CS Group
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Endpoint tests for publishing feature in catalog"""

# pylint: disable=unused-argument

import asyncio
import copy
import json
import time
from datetime import datetime
from unittest.mock import patch
from uuid import UUID

import fastapi
import pytest
from rs_server_catalog.data_management import stac_manager, timestamps_extension

DATE_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


class TestCatalogPublishFeature:
    """Class used to group tests that publish a feature"""

    @pytest.mark.parametrize("method", ["POST", "PUT"])
    def test_source_for_publication_rollback(
        self,
        init_buckets,
        client,
        a_minimal_collection,
        a_correct_feature,
        method,
    ):
        """A failure updating the second source rolls back the item and both source updates."""
        items_url = "/catalog/collections/fixture_owner:fixture_collection/items"
        feature = copy.deepcopy(a_correct_feature)
        feature["collection"] = "fixture_collection"
        feature["assets"] = {}
        source_urls = [f"{items_url}/source-a", f"{items_url}/source-c"]
        for source_url in source_urls:
            source = {**feature, "id": source_url.rsplit("/", 1)[-1]}
            assert client.post(items_url, json=source).status_code == fastapi.status.HTTP_201_CREATED

        derived = {**feature, "id": "derived-b"}
        derived_url = f"{items_url}/{derived['id']}"
        if method == "PUT":
            # A failed replacement must preserve the previous item metadata.
            assert client.post(items_url, json=derived).status_code == fastapi.status.HTTP_201_CREATED
        original_item = client.get(derived_url)
        assert original_item.status_code == (200 if method == "PUT" else 404)
        original_sources = [client.get(url).json() for url in source_urls]
        derived["links"] = [{"rel": "derived_from", "href": url, "type": "application/geo+json"} for url in source_urls]

        original_dbfunc = stac_manager.dbfunc
        updated_sources = []

        async def fail_second_source(conn, operation, item):
            # Allow the first source update to reach PostgreSQL before failing the second.
            updated_sources.append(item["id"])
            if item["id"] == "source-c":
                raise fastapi.HTTPException(status_code=500, detail="Simulated source update failure")
            return await original_dbfunc(conn, operation, item)

        publish_url = items_url if method == "POST" else derived_url
        with patch.object(stac_manager, "dbfunc", side_effect=fail_second_source):
            response = client.request(method, publish_url, json=derived)
        assert response.status_code == fastapi.status.HTTP_500_INTERNAL_SERVER_ERROR
        assert updated_sources == ["source-a", "source-c"]

        # Both source items and the derived item must match their pre-request state.
        for url, original in zip(source_urls, original_sources):
            assert client.get(url).json() == original
        restored_item = client.get(derived_url)
        assert restored_item.status_code == original_item.status_code
        if method == "PUT":
            assert restored_item.json() == original_item.json()

        # Retrying the same request succeeds; republishing it must not duplicate links.
        expected_status = fastapi.status.HTTP_201_CREATED if method == "POST" else fastapi.status.HTTP_200_OK
        assert client.request(method, publish_url, json=derived).status_code == expected_status
        assert client.put(derived_url, json=derived).status_code == fastapi.status.HTTP_200_OK

        # A second derived product must add its own link without replacing the first.
        second = {**derived, "id": "derived-d"}
        assert client.post(items_url, json=second).status_code == fastapi.status.HTTP_201_CREATED
        for source_url in source_urls:
            links = client.get(source_url).json()["links"]
            assert sorted(link["href"] for link in links if link["rel"] == "source_for") == [
                f"http://testserver{derived_url}",
                f"http://testserver{items_url}/{second['id']}",
            ]
        # Delete the collection while the S3 and OSAM mocks are still active.
        assert (
            client.delete("/catalog/collections/fixture_owner:fixture_collection").status_code
            == fastapi.status.HTTP_200_OK
        )

    def test_create_new_minimal_feature(self, init_buckets, client, a_minimal_collection, a_correct_feature):
        """Test that a feature is correctly published into catalogDB
        ENDPOINT: POST /catalog/collections/{user:collection}/items
        ENDPOINT: GET /catalog/collections/{user:collection}/items
        ENDPOINT: GET /catalog/collections/{user:collection}/items/{featureID}"""
        # Change correct feature collection id to match with minimal collection and post it
        a_correct_feature["collection"] = "fixture_collection"

        # Add a rs-odata-prip dummy UUID to the feature to post
        # This is to make sure it is actually removed and replaced by a new one generated by the catalog
        a_correct_feature["properties"]["externalIds"] = [{"scheme": "rs-odata-prip", "value": "12345"}]

        feature_post_response = client.post(
            "/catalog/collections/fixture_owner:fixture_collection/items",
            json=a_correct_feature,
        )
        assert feature_post_response.status_code == fastapi.status.HTTP_201_CREATED
        # Check if the future is correctly posted to catalog
        check_features_response = client.get("/catalog/collections/fixture_owner:fixture_collection/items")
        assert check_features_response.status_code == fastapi.status.HTTP_200_OK
        # Test if query returns only one feature for this collection
        returned_features = json.loads(check_features_response.content)
        assert returned_features["numberReturned"] == 1
        # Test feature content
        assert returned_features["features"][0]["id"] == a_correct_feature["id"]
        assert returned_features["features"][0]["geometry"] == a_correct_feature["geometry"]
        assert returned_features["features"][0]["properties"]["owner"] == "fixture_owner"
        external_ids = returned_features["features"][0]["properties"]["externalIds"]
        generated_uuids = [external_id for external_id in external_ids if external_id["scheme"] == "rs-odata-prip"]
        assert len(generated_uuids) == 1
        assert str(UUID(generated_uuids[0]["value"])) == generated_uuids[0]["value"]
        # Get feature using specific endpoint with featureID
        feature_id = a_correct_feature["id"]
        specific_feature_response = client.get(
            f"/catalog/collections/fixture_owner:fixture_collection/items/{feature_id}",
        )
        assert specific_feature_response.status_code == fastapi.status.HTTP_200_OK
        specific_feature = json.loads(check_features_response.content)
        # Check that specific feature is exactly match for previous one
        assert specific_feature["features"][0] == returned_features["features"][0]
        assert (
            client.delete("/catalog/collections/fixture_owner:fixture_collection").status_code
            == fastapi.status.HTTP_200_OK
        )

    def test_create_update_item_uuid(self, init_buckets, client, a_minimal_collection, a_correct_feature):
        """Test that an item's UUID is generated on creation and cannot be changed by PUT or PATCH."""
        feature = copy.deepcopy(a_correct_feature)
        feature["collection"] = "fixture_collection"
        items_url = "/catalog/collections/fixture_owner:fixture_collection/items"
        item_url = f"{items_url}/{feature['id']}"

        # Create a new item
        create_response = client.post(items_url, json=feature)
        assert create_response.status_code == fastapi.status.HTTP_201_CREATED

        # Retrieve the UUID generated for this new item
        created_item_response = client.get(item_url)
        assert created_item_response.status_code == fastapi.status.HTTP_200_OK
        original_item = created_item_response.json()
        original_uuid = next(
            external_id["value"]
            for external_id in original_item["properties"]["externalIds"]
            if external_id["scheme"] == "rs-odata-prip"
        )
        assert str(UUID(original_uuid)) == original_uuid

        # Update the item with a PUT request including a different UUID
        new_uuid = "00000000-0000-0000-0000-000000000001"
        updated_feature = copy.deepcopy(feature)
        updated_feature.pop("collection")
        updated_feature["properties"]["externalIds"] = copy.deepcopy(original_item["properties"]["externalIds"])
        updated_uuid = next(
            external_id
            for external_id in updated_feature["properties"]["externalIds"]
            if external_id["scheme"] == "rs-odata-prip"
        )
        updated_uuid["value"] = new_uuid
        updated_feature["properties"]["width"] = 3000

        update_response = client.put(item_url, json=updated_feature)
        assert update_response.status_code == fastapi.status.HTTP_200_OK

        # Check that the item was correctly updated but that the UUID is still the original one
        updated_item_response = client.get(item_url)
        assert updated_item_response.status_code == fastapi.status.HTTP_200_OK
        updated_item = updated_item_response.json()
        assert (
            next(
                external_id["value"]
                for external_id in updated_item["properties"]["externalIds"]
                if external_id["scheme"] == "rs-odata-prip"
            )
            == original_uuid
        )
        assert updated_item["properties"]["width"] == 3000

        # Same with a PATCH request
        patch_response = client.patch(
            item_url,
            json={
                "properties": {
                    "externalIds": [{"scheme": "rs-odata-prip", "value": new_uuid}],
                    "width": 3500,
                },
            },
        )
        assert patch_response.status_code == fastapi.status.HTTP_200_OK

        # Check also that the item is correctly updated but that the UUID is still the original one
        patched_item_response = client.get(item_url)
        assert patched_item_response.status_code == fastapi.status.HTTP_200_OK
        patched_item = patched_item_response.json()
        assert (
            next(
                external_id["value"]
                for external_id in patched_item["properties"]["externalIds"]
                if external_id["scheme"] == "rs-odata-prip"
            )
            == original_uuid
        )
        assert patched_item["properties"]["width"] == 3500
        assert (
            client.delete("/catalog/collections/fixture_owner:fixture_collection").status_code
            == fastapi.status.HTTP_200_OK
        )

    def test_update_item_timestamps_not_in_event_loop(
        self,
        init_buckets,
        client,
        a_minimal_collection,
        a_correct_feature,
    ):
        """The PUT reads the storage configuration from OSAM (blocking http call): it must not run in the event loop."""
        feature = copy.deepcopy(a_correct_feature)
        feature["collection"] = "fixture_collection"
        items_url = "/catalog/collections/fixture_owner:fixture_collection/items"
        assert client.post(items_url, json=feature).status_code == fastapi.status.HTTP_201_CREATED

        running_loops = []
        original = timestamps_extension.set_timestamps_for_update

        def spy(*args, **kwargs):
            try:
                asyncio.get_running_loop()
                running_loops.append(True)
            except RuntimeError:
                running_loops.append(False)
            return original(*args, **kwargs)

        feature.pop("collection")
        with patch.object(timestamps_extension, "set_timestamps_for_update", spy):
            response = client.put(f"{items_url}/{feature['id']}", json=feature)
        assert response.status_code == fastapi.status.HTTP_200_OK
        assert running_loops == [False]
        assert (
            client.delete("/catalog/collections/fixture_owner:fixture_collection").status_code
            == fastapi.status.HTTP_200_OK
        )

    @pytest.mark.parametrize("product_type", ["missing", None, "", "   ", 123, [], {}])
    def test_create_item_requires_product_type(self, client, a_minimal_collection, a_correct_feature, product_type):
        """Reject missing or unfilled product types before processing item assets."""
        feature = copy.deepcopy(a_correct_feature)
        feature["collection"] = "fixture_collection"
        if product_type == "missing":
            feature["properties"].pop("product:type", None)
        else:
            feature["properties"]["product:type"] = product_type

        response = client.post("/catalog/collections/fixture_owner:fixture_collection/items", json=feature)

        assert response.status_code == fastapi.status.HTTP_400_BAD_REQUEST
        assert response.json() == {
            "code": "BadRequest",
            "description": "Cannot create or update item: 'product:type' must be a non-empty string in 'properties'.",
        }
        response = client.get(f"/catalog/collections/fixture_owner:fixture_collection/items/{feature['id']}")
        assert response.status_code == fastapi.status.HTTP_404_NOT_FOUND

    @pytest.mark.parametrize("product_type", ["missing", None, "", "   ", 123, [], {}])
    def test_update_item_requires_product_type(
        self,
        init_buckets,
        client,
        a_minimal_collection,
        a_correct_feature,
        product_type,
    ):
        """A replacement cannot remove or invalidate an existing item's product type."""
        feature = copy.deepcopy(a_correct_feature)
        feature["collection"] = "fixture_collection"
        items_url = "/catalog/collections/fixture_owner:fixture_collection/items"
        response = client.post(items_url, json=feature)
        assert response.status_code == fastapi.status.HTTP_201_CREATED
        item_url = f"{items_url}/{feature['id']}"
        original = client.get(item_url).json()
        if product_type == "missing":
            feature["properties"].pop("product:type")
        else:
            feature["properties"]["product:type"] = product_type

        response = client.put(item_url, json=feature)

        assert response.status_code == fastapi.status.HTTP_400_BAD_REQUEST
        assert response.json() == {
            "code": "BadRequest",
            "description": "Cannot create or update item: 'product:type' must be a non-empty string in 'properties'.",
        }
        response = client.get(item_url)
        assert response.status_code == fastapi.status.HTTP_200_OK
        assert response.json() == original
        assert (
            client.delete("/catalog/collections/fixture_owner:fixture_collection").status_code
            == fastapi.status.HTTP_200_OK
        )

    def test_get_non_existent_feature(self, client, a_minimal_collection):
        """
        Testing GET feature endpoint with a non-existent feature ID.
        """
        # Try to get a non-existent feature from a non-existing collection
        feature_post_response = client.get("/catalog/collections/non_owner:non_collection/items/non_feature_id")
        assert feature_post_response.status_code == fastapi.status.HTTP_404_NOT_FOUND
        # Try to get a non-existent feature from an existing collection
        feature_post_response = client.get(
            "/catalog/collections/fixture_owner:fixture_collection/items/incorrect_feature_id",
        )
        assert feature_post_response.status_code == fastapi.status.HTTP_404_NOT_FOUND
        assert (
            client.delete("/catalog/collections/fixture_owner:fixture_collection").status_code
            == fastapi.status.HTTP_200_OK
        )

    def test_update_with_a_correct_feature(self, init_buckets, client, a_minimal_collection, a_correct_feature):
        """
        ENDPOINT: PUT: /catalog/collections/{user:collection}/items/{featureID}
        """
        # Change correct feature collection id to match with minimal collection and post it
        a_correct_feature["collection"] = "fixture_collection"
        # Post the correct feature to catalog
        feature_post_response = client.post(
            "/catalog/collections/fixture_owner:fixture_collection/items",
            json=a_correct_feature,
        )
        assert feature_post_response.status_code == fastapi.status.HTTP_201_CREATED
        # Update the feature and PUT it into catalogDB
        updated_feature_sent = copy.deepcopy(a_correct_feature)
        updated_feature_sent["bbox"] = copy.deepcopy(a_correct_feature["bbox"])
        del updated_feature_sent["collection"]
        updated_feature_sent["properties"]["externalIds"] = feature_post_response.json()["properties"]["externalIds"]

        feature_put_response = client.put(
            f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}",
            json=updated_feature_sent,
        )
        assert feature_put_response.status_code == fastapi.status.HTTP_200_OK
        # Test the updated feature from catalog
        updated_feature = client.get(
            f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}",
        )
        assert updated_feature.status_code == fastapi.status.HTTP_200_OK
        updated_feature = json.loads(updated_feature.content)
        # Test that ID has changed, but other arbitrary field not
        assert updated_feature["bbox"] == updated_feature_sent["bbox"]
        assert updated_feature["geometry"] == a_correct_feature["geometry"]
        assert updated_feature["properties"]["externalIds"] == feature_post_response.json()["properties"]["externalIds"]
        assert (
            client.delete("/catalog/collections/fixture_owner:fixture_collection").status_code
            == fastapi.status.HTTP_200_OK
        )

    def test_update_timestamp_feature(  # pylint: disable=too-many-locals
        self,
        init_buckets,
        client,
        a_minimal_collection,
        a_correct_feature,
    ):
        """
        ENDPOINT: PUT: /catalog/collections/{user:collection}/items/{featureID}
        """
        # Change correct feature collection id to match with minimal collection and post it
        a_correct_feature["collection"] = "fixture_collection"
        # Post the correct feature to catalog
        feature_post_response = client.post(
            "/catalog/collections/fixture_owner:fixture_collection/items",
            json=a_correct_feature,
        )

        assert feature_post_response.status_code == fastapi.status.HTTP_201_CREATED

        content = json.loads(feature_post_response.content)
        first_published_date = content["properties"]["published"]
        # Update the feature and PUT it into catalogDB
        updated_feature_sent = copy.deepcopy(a_correct_feature)
        updated_feature_sent["bbox"] = copy.deepcopy(a_correct_feature["bbox"])
        del updated_feature_sent["collection"]
        updated_feature_sent["properties"]["externalIds"] = feature_post_response.json()["properties"]["externalIds"]

        # Test that updated field is correctly updated.
        updated_timestamp = json.loads(feature_post_response.content)["properties"]["updated"]
        time.sleep(1)

        feature_put_response = client.put(
            f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}",
            json=updated_feature_sent,
        )
        content = json.loads(feature_put_response.content)

        new_updated_timestamp = content["properties"]["updated"]

        # Test that "updated" field is correctly updated.
        assert updated_timestamp != new_updated_timestamp

        # Test that "published" is the same after the update.
        assert content["properties"]["published"] == first_published_date
        # Test that "expires" field has been updated.
        published_date = datetime.strptime(content["properties"]["published"], DATE_FORMAT)
        expiration_date = datetime.strptime(content["properties"]["expires"], DATE_FORMAT)
        date_diff = expiration_date.date() - published_date.date()

        assert date_diff.days == 30

        assert feature_put_response.status_code == fastapi.status.HTTP_200_OK
        # client.delete("/catalog/collections/fixture_owner:fixture_collection")
        deletion = client.delete("/catalog/collections/fixture_owner:fixture_collection")
        assert deletion.status_code == fastapi.status.HTTP_200_OK

    def test_update_timestamp_feature_with_no_publish(  # pylint: disable=too-many-locals
        self,
        init_buckets,
        client,
        a_minimal_collection,
        a_correct_feature,
    ):
        """
        ENDPOINT: PUT: /catalog/collections/{user:collection}/items/{featureID}
        item with no published in properties
        """
        with patch(
            "rs_server_catalog.data_management.timestamps_extension.set_timestamps_for_creation",
        ) as mock_creation:

            # Define the mock behavior to set 'published' = None
            def mock_creation_behavior(item):
                item = item.copy()
                item["properties"]["published"] = None
                return item

            mock_creation.side_effect = mock_creation_behavior
            # Change correct feature collection id to match with minimal collection and post it
            a_correct_feature["collection"] = "fixture_collection"
            # Post the correct feature to catalog
            feature_post_response = client.post(
                "/catalog/collections/fixture_owner:fixture_collection/items",
                json=a_correct_feature,
            )

            assert feature_post_response.status_code == fastapi.status.HTTP_201_CREATED

            # Update the feature and PUT it into catalogDB
            updated_feature_sent = copy.deepcopy(a_correct_feature)
            updated_feature_sent["bbox"] = copy.deepcopy(a_correct_feature["bbox"])
            del updated_feature_sent["collection"]

            # Test that updated field is correctly updated.
            time.sleep(1)

            feature_put_response = client.put(
                f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}",
                json=updated_feature_sent,
            )

            assert feature_put_response.status_code == fastapi.status.HTTP_400_BAD_REQUEST
            content = json.loads(feature_put_response.content)
            assert content["code"] == "BadRequest"
            assert content["description"] == f"Item {a_correct_feature['id']} not found."

            deletion = client.delete("/catalog/collections/fixture_owner:fixture_collection")
            assert deletion.status_code == fastapi.status.HTTP_200_OK

    def test_update_timestamp_feature_fails_with_unfound_item(
        self,
        init_buckets,
        client,
        a_minimal_collection,
        a_correct_feature,
    ):
        """
        ENDPOINT: PUT: /catalog/collections/{user:collection}/items/{featureID}
        """
        # Change correct feature collection id to match with minimal collection and post it
        a_correct_feature["collection"] = "fixture_collection"
        # Post the correct feature to catalog
        feature_post_response = client.post(
            "/catalog/collections/fixture_owner:fixture_collection/items",
            json=a_correct_feature,
        )

        assert feature_post_response.status_code == fastapi.status.HTTP_201_CREATED

        # Update the feature and PUT it into catalogDB
        updated_feature_sent = copy.deepcopy(a_correct_feature)
        updated_feature_sent["bbox"] = [77]
        del updated_feature_sent["collection"]

        path = "/catalog/collections/fixture_owner:fixture_collection/items/NOT_FOUND_ITEM"
        feature_put_response = client.put(
            path,
            json=updated_feature_sent,
        )
        assert feature_put_response.status_code == fastapi.status.HTTP_400_BAD_REQUEST

    def test_update_feature_in_non_existing_collection_fails(
        self,
        client,
        a_minimal_collection,
        a_correct_feature,
    ):
        """
        ENDPOINT: PUT: /catalog/collections/{user:collection}/items/{featureID}
        with collection as non existing collection
        """
        # Change correct feature collection id to match with minimal collection
        a_correct_feature["collection"] = "fixture_collection"
        # Put feature in non existing collection
        non_existing_collection = "NON_EXISTING_FIXTURE_COLLECTION"
        feature_put_response = client.put(
            f"/catalog/collections/fixture_owner:{non_existing_collection}/items/{a_correct_feature['id']}",
            json=a_correct_feature,
        )

        assert feature_put_response.status_code == fastapi.status.HTTP_404_NOT_FOUND
        assert feature_put_response.json() == {
            "code": "NotFound",
            "description": f"Collection {non_existing_collection} does not exist.",
        }

    def test_add_feature_in_non_existing_collection_fails(
        self,
        client,
        a_minimal_collection,
        a_correct_feature,
    ):
        """
        ENDPOINT: POST: /catalog/collections/{user:collection}/items/
        with collection as non existing collection
        """
        # Change correct feature collection id to match with minimal collection and post it
        a_correct_feature["collection"] = "fixture_collection"
        # Post the correct feature to catalog
        non_existing_collection = "NON_EXISTING_FIXTURE_COLLECTION"
        feature_post_response = client.post(
            f"/catalog/collections/fixture_owner:{non_existing_collection}/items",
            json=a_correct_feature,
        )

        assert feature_post_response.status_code == fastapi.status.HTTP_404_NOT_FOUND
        assert feature_post_response.json() == {
            "code": "NotFound",
            "description": f"Collection {non_existing_collection} does not exist.",
        }

    def test_update_with_an_incorrect_feature(self, init_buckets, client, a_minimal_collection, a_correct_feature):
        """Testing POST feature endpoint with a wrong-formatted field (BBOX)."""
        # Change correct feature collection id to match with minimal collection and post it
        a_correct_feature["collection"] = "fixture_collection"
        # Post the correct feature to catalog
        get_response = client.get(
            f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}",
        )

        if get_response.status_code == fastapi.status.HTTP_200_OK:
            client.delete(f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}")

        feature_post_response = client.post(
            "/catalog/collections/fixture_owner:fixture_collection/items",
            json=a_correct_feature,
        )
        assert feature_post_response.status_code == fastapi.status.HTTP_201_CREATED
        # Update the feature with an incorrect value and PUT it into catalogDB
        updated_feature_sent = copy.deepcopy(a_correct_feature)
        updated_feature_sent["bbox"] = "Incorrect_bbox_value"
        del updated_feature_sent["collection"]
        updated_feature_sent["properties"]["externalIds"] = feature_post_response.json()["properties"]["externalIds"]

        response = client.put(
            f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}",
            json=updated_feature_sent,
        )
        assert response.status_code == fastapi.status.HTTP_400_BAD_REQUEST

    def test_delete_a_correct_feature(self, init_buckets, client, a_minimal_collection, a_correct_feature):
        """
        ENDPOINT: DELETE: /catalog/collections/{user:collection}/items/{featureID}
        """
        a_correct_feature["collection"] = "fixture_collection"

        get_response = client.get(
            f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}",
        )

        if get_response.status_code == fastapi.status.HTTP_200_OK:
            client.delete(f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}")

        # Post the correct feature to catalog
        feature_post_response = client.post(
            "/catalog/collections/fixture_owner:fixture_collection/items",
            json=a_correct_feature,
        )
        assert feature_post_response.status_code == fastapi.status.HTTP_201_CREATED
        # Delete the feature from catalogDB
        delete_response = client.delete(
            f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}",
        )
        assert delete_response.status_code == fastapi.status.HTTP_200_OK
        # Test that feature was correctly removed from catalogDB

        response = client.get(f"/catalog/collections/fixture_owner:fixture_collection/items/{a_correct_feature['id']}")
        assert response.status_code == fastapi.status.HTTP_404_NOT_FOUND

        # Test that collection is now empty
        collection_content_response = client.get("/catalog/collections/fixture_owner:fixture_collection/items")
        assert collection_content_response.status_code == fastapi.status.HTTP_200_OK
        collection_content_response = json.loads(collection_content_response.content)
        assert collection_content_response["numberReturned"] == 0
        assert (
            client.delete("/catalog/collections/fixture_owner:fixture_collection").status_code
            == fastapi.status.HTTP_200_OK
        )

    def test_delete_a_non_existing_feature(self, client, a_minimal_collection):
        """
        Test DELETE feature endpoint on non-existing feature.
        """
        response = client.delete("/catalog/collections/fixture_owner:fixture_collection/items/non_existent_feature")
        assert response.status_code == fastapi.status.HTTP_404_NOT_FOUND
