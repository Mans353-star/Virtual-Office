from pathlib import Path

import pytest

from storage_backend import GoogleCloudStorageBackend, LocalStorageBackend, create_storage_backend


TENANT_A = "a" * 32
TENANT_B = "b" * 32


def test_local_storage_is_tenant_prefixed_and_deletes(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"safe")
    backend = LocalStorageBackend(tmp_path / "store")
    uri = backend.upload(TENANT_A, "outputs/result.bin", source)
    assert uri.startswith("local://tenants/" + TENANT_A)
    assert (tmp_path / "store" / "tenants" / TENANT_A / "outputs" / "result.bin").read_bytes() == b"safe"
    assert backend.delete(TENANT_A, "outputs/result.bin")
    assert not backend.delete(TENANT_A, "outputs/result.bin")


@pytest.mark.parametrize("tenant,key", [
    ("../escape", "a.bin"), (TENANT_A, "../escape"), (TENANT_A, "/absolute"),
    (TENANT_A, "a//b"), (TENANT_A, "a\\b"),
])
def test_storage_rejects_path_traversal(tmp_path, tenant, key):
    backend = LocalStorageBackend(tmp_path / "store")
    with pytest.raises(ValueError):
        backend.delete(tenant, key)


class FakeBlob:
    def __init__(self, name):
        self.name = name
        self.uploaded = None
        self.deleted = False

    def upload_from_filename(self, path, **kwargs):
        self.uploaded = path

    def exists(self):
        return self.uploaded is not None and not self.deleted

    def delete(self):
        self.deleted = True

    def generate_signed_url(self, **kwargs):
        self.signed_args = kwargs
        return "https://storage.googleapis.test/signed"


class FakeBucket:
    name = "mintora-test-bucket"

    def __init__(self):
        self.blobs = {}

    def blob(self, name):
        return self.blobs.setdefault(name, FakeBlob(name))


class FakeClient:
    def __init__(self):
        self.test_bucket = FakeBucket()

    def bucket(self, name):
        assert name == self.test_bucket.name
        return self.test_bucket


def test_gcs_adapter_uses_tenant_prefix_and_scoped_signed_url(tmp_path):
    source = tmp_path / "input.bin"
    source.write_bytes(b"payload")
    client = FakeClient()
    backend = GoogleCloudStorageBackend("mintora-test-bucket", client=client)
    uri = backend.upload(TENANT_A, "uploads/input.bin", source)
    assert uri.startswith("gs://mintora-test-bucket/mintora/tenants/" + TENANT_A)
    blob = client.test_bucket.blobs["mintora/tenants/" + TENANT_A + "/uploads/input.bin"]
    assert blob.uploaded == str(source.resolve())
    assert backend.signed_url(TENANT_A, "uploads/input.bin", method="GET", ttl_seconds=120).startswith("https://")
    assert blob.signed_args["method"] == "GET"
    assert blob.signed_args["expiration"] == 120
    assert backend.delete(TENANT_A, "uploads/input.bin")


def test_gcs_adapter_rejects_unbounded_signed_url_and_write_methods():
    backend = GoogleCloudStorageBackend("mintora-test-bucket", client=FakeClient())
    with pytest.raises(ValueError):
        backend.signed_url(TENANT_A, "file.bin", ttl_seconds=99999)
    with pytest.raises(ValueError):
        backend.signed_url(TENANT_A, "file.bin", method="DELETE")



def test_storage_factory_defaults_to_local_and_requires_bucket_for_gcs(tmp_path):
    local = create_storage_backend(environ={"MINTORA_LOCAL_STORAGE_ROOT": str(tmp_path / "local")})
    assert isinstance(local, LocalStorageBackend)
    with pytest.raises(ValueError, match="MINTORA_GCS_BUCKET"):
        create_storage_backend(environ={"MINTORA_STORAGE_BACKEND": "gcs"})
    cloud = create_storage_backend(
        environ={"MINTORA_STORAGE_BACKEND": "gcs", "MINTORA_GCS_BUCKET": "mintora-test-bucket"},
        gcs_client=FakeClient(),
    )
    assert isinstance(cloud, GoogleCloudStorageBackend)
