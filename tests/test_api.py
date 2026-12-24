"""End-to-end API tests with an isolated temp database."""
import io
import json
import os

import pytest

CSV = """date,region,units,revenue
2025-01-01,West,10,100.0
2025-01-02,West,20,250.0
2025-01-03,East,5,75.5
2025-01-04,East,15,180.0
"""


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("INSIGHTBOARD_DB", str(tmp_path / "test.db"))
    import db
    import app as app_module

    db.init_db()
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def _upload(client):
    data = {"file": (io.BytesIO(CSV.encode()), "sales.csv")}
    return client.post("/upload", data=data, content_type="multipart/form-data")


def test_upload_and_dataset_page(client):
    resp = _upload(client)
    assert resp.status_code == 302  # redirect to the dataset page
    page = client.get("/datasets/1")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "region" in html and "revenue" in html
    assert "Chart builder" in html


def test_upload_strips_bom_from_first_column(client):
    # Excel-saved CSVs start with a UTF-8 BOM; without stripping it the
    # first column is named "\ufeffdate" and nothing matches it
    bom_csv = b"\xef\xbb\xbf" + CSV.encode()
    data = {"file": (io.BytesIO(bom_csv), "sales.csv")}
    resp = client.post("/upload", data=data, content_type="multipart/form-data")
    assert resp.status_code == 302
    page = client.get("/datasets/1")
    html = page.get_data(as_text=True)
    assert "date" in html
    assert "\ufeffdate" not in html


def test_preview_bar_chart(client):
    _upload(client)
    resp = client.post(
        "/api/preview",
        json={"dataset_id": 1, "chart_type": "bar", "x_col": "region",
              "y_col": "revenue", "agg": "sum"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["labels"] == ["East", "West"]
    assert body["values"] == [255.5, 350.0]


def test_preview_count_agg(client):
    _upload(client)
    resp = client.post(
        "/api/preview",
        json={"dataset_id": 1, "chart_type": "bar", "x_col": "region", "agg": "count"},
    )
    assert resp.get_json()["values"] == [2, 2]


def test_preview_scatter(client):
    _upload(client)
    resp = client.post(
        "/api/preview",
        json={"dataset_id": 1, "chart_type": "scatter",
              "x_col": "units", "y_col": "revenue"},
    )
    body = resp.get_json()
    assert len(body["points"]) == 4
    assert body["points"][0] == {"x": 10.0, "y": 100.0}


def test_preview_bad_agg(client):
    _upload(client)
    resp = client.post(
        "/api/preview",
        json={"dataset_id": 1, "chart_type": "bar", "x_col": "region",
              "y_col": "revenue", "agg": "median"},
    )
    # was silently treated as sum before; an unknown agg is a client error
    assert resp.status_code == 400
    assert "median" in resp.get_json()["error"]


def test_preview_bad_agg_without_y_col(client):
    # same hole as test_preview_bad_agg, but with no Y column the bogus
    # agg used to fall through to the count branch and return 200
    _upload(client)
    resp = client.post(
        "/api/preview",
        json={"dataset_id": 1, "chart_type": "bar", "x_col": "region",
              "agg": "median"},
    )
    assert resp.status_code == 400
    assert "median" in resp.get_json()["error"]


def test_preview_bad_column(client):
    _upload(client)
    resp = client.post(
        "/api/preview",
        json={"dataset_id": 1, "chart_type": "bar", "x_col": "nope", "agg": "count"},
    )
    assert resp.status_code == 400


def test_preview_non_numeric_y_column(client):
    # a text column as the Y value used to return an empty chart with no
    # explanation; now it's a clear 400
    _upload(client)
    resp = client.post(
        "/api/preview",
        json={"dataset_id": 1, "chart_type": "bar", "x_col": "region",
              "y_col": "region", "agg": "sum"},
    )
    assert resp.status_code == 400
    assert "no numeric values" in resp.get_json()["error"]


def test_save_chart_and_dashboard_flow(client):
    _upload(client)
    # save a chart, creating a new dashboard inline
    resp = client.post(
        "/api/charts",
        json={"dataset_id": 1, "title": "Revenue by region", "chart_type": "bar",
              "x_col": "region", "y_col": "revenue", "agg": "sum",
              "new_dashboard_name": "My dashboard"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    dash_id, chart_id = body["dashboard_id"], body["chart_id"]

    # dashboard page renders the chart card
    page = client.get(f"/dashboards/{dash_id}")
    assert page.status_code == 200
    assert "Revenue by region" in page.get_data(as_text=True)

    # chart data endpoint serves the saved config
    data = client.get(f"/api/charts/{chart_id}/data").get_json()
    assert data["values"] == [255.5, 350.0]

    # delete the chart
    assert client.delete(f"/api/charts/{chart_id}").status_code == 200
    assert client.get(f"/api/charts/{chart_id}/data").status_code == 404


def test_delete_dataset(client):
    _upload(client)
    assert client.post("/datasets/1/delete").status_code == 302
    assert client.get("/datasets/1").status_code == 302  # gone -> redirect home


def test_delete_missing_dataset_says_not_found(client):
    # deleting an id that was never uploaded used to flash "Dataset
    # deleted."; now it says the dataset wasn't found
    resp = client.post("/datasets/999/delete", follow_redirects=True)
    assert resp.status_code == 200
    assert b"Dataset not found." in resp.data
    assert b"Dataset deleted." not in resp.data


def test_reject_non_csv(client):
    data = {"file": (io.BytesIO(b"hello"), "notes.txt")}
    resp = client.post("/upload", data=data, content_type="multipart/form-data")
    assert resp.status_code == 302
    # nothing was stored
    assert b"No datasets yet" in client.get("/").get_data()


def test_save_chart_rejects_non_numeric_dashboard_id(client):
    _upload(client)
    resp = client.post(
        "/api/charts",
        json={"dataset_id": 1, "title": "Bad id", "chart_type": "bar",
              "x_col": "region", "agg": "sum", "dashboard_id": "nope"},
    )
    assert resp.status_code == 400
    assert "dashboard_id" in resp.get_json()["error"]


def test_save_chart_validates_config_before_saving(client):
    # a bad column or aggregation used to save fine (200) and then break
    # every dashboard load with a 400 on the stored chart
    _upload(client)
    base = {"dataset_id": 1, "title": "Bad", "chart_type": "bar",
            "new_dashboard_name": "My dashboard"}
    bad_x = client.post("/api/charts", json={**base, "x_col": "nope",
                                             "y_col": "revenue", "agg": "sum"})
    assert bad_x.status_code == 400
    assert "nope" in bad_x.get_json()["error"]
    bad_agg = client.post("/api/charts", json={**base, "x_col": "region",
                                               "y_col": "revenue", "agg": "median"})
    assert bad_agg.status_code == 400
    assert "median" in bad_agg.get_json()["error"]
    bad_scatter = client.post("/api/charts", json={**base, "chart_type": "scatter",
                                                   "x_col": "units"})
    assert bad_scatter.status_code == 400
    assert "scatter" in bad_scatter.get_json()["error"]
    # nothing was stored: the next valid save gets the first ids
    good = client.post("/api/charts", json={**base, "x_col": "region",
                                            "y_col": "revenue", "agg": "sum"})
    assert good.status_code == 200
    assert good.get_json()["chart_id"] == 1
    assert good.get_json()["dashboard_id"] == 1


def test_save_chart_non_string_title_and_dashboard_name(client):
    # a JSON list for title/new_dashboard_name used to 500 on .strip()
    # before any validation ran; both now get a field-named 400
    _upload(client)
    base = {"dataset_id": 1, "chart_type": "bar", "x_col": "region",
            "y_col": "revenue", "agg": "sum",
            "new_dashboard_name": "My dashboard"}
    bad_title = client.post("/api/charts", json={**base, "title": ["x"]})
    assert bad_title.status_code == 400
    assert "title" in bad_title.get_json()["error"]
    bad_name = client.post(
        "/api/charts",
        json={**base, "title": "Ok", "new_dashboard_name": ["D"]},
    )
    assert bad_name.status_code == 400
    assert "new_dashboard_name" in bad_name.get_json()["error"]
    # nothing was stored: the next valid save gets the first ids
    good = client.post("/api/charts", json={**base, "title": "Ok"})
    assert good.status_code == 200
    assert good.get_json()["chart_id"] == 1
    assert good.get_json()["dashboard_id"] == 1


def test_delete_missing_dashboard_says_not_found(client):
    resp = client.post("/dashboards/999/delete", follow_redirects=True)
    assert resp.status_code == 200
    assert b"Dashboard not found." in resp.data
    assert b"Dashboard deleted." not in resp.data


def test_delete_existing_dashboard_still_works(client):
    client.post("/dashboards", data={"name": "Sales"})
    resp = client.post("/dashboards/1/delete", follow_redirects=True)
    assert resp.status_code == 200
    assert b"Dashboard deleted." in resp.data
