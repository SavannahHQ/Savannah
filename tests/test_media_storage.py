from django.core.files.base import ContentFile

from savannah.utils import PublicMediaStorage


def test_public_media_is_stored_under_media_and_readable_by_anyone(remote_service):
    """A saved upload is sent to the bucket's media/ folder with a public-read ACL."""
    object_path = "/savannah-uploads/media/community_logos/logo.png"
    remote_service.responses[("PUT", object_path)] = ("application/xml", b"")
    storage = PublicMediaStorage(
        access_key="test-access-key",
        secret_key="test-secret-key",  # nosec B106
        bucket_name="savannah-uploads",
        endpoint_url=remote_service.url,
    )

    name = storage.save("community_logos/logo.png", ContentFile(b"logo bytes"))

    assert name == "community_logos/logo.png"
    (upload,) = [
        request for request in remote_service.requests if request.method == "PUT"
    ]
    assert upload.path == object_path
    assert upload.headers["x-amz-acl"] == "public-read"
    assert upload.body == b"logo bytes"
