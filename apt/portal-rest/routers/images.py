#
# Copyright (c) 2008-2025 University of Utah and the Flux Group.
# 
# {{{GENIPUBLIC-LICENSE
# 
# GENI Public License
# 
# Permission is hereby granted, free of charge, to any person obtaining
# a copy of this software and/or hardware specification (the "Work") to
# deal in the Work without restriction, including without limitation the
# rights to use, copy, modify, merge, publish, distribute, sublicense,
# and/or sell copies of the Work, and to permit persons to whom the Work
# is furnished to do so, subject to the following conditions:
# 
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Work.
# 
# THE WORK IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS
# OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
# HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
# WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE WORK OR THE USE OR OTHER DEALINGS
# IN THE WORK.
# 
# }}}
#

import logging
import os
import shlex
import tempfile
from typing import Annotated
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    Request,
    build_opener,
)
from uuid import uuid4
from xml.etree import ElementTree

from fastapi import APIRouter, Depends, status

from app import AccessCheck, config
from ..api.models import (
    ImageImport,
    ImageImportResponse,
)
from ..dependencies import (
    PortalException,
    SUEXEC,
    get_current_user,
)
from ..WebTask import WebTask

LOG = logging.getLogger("uvicorn.error")

router = APIRouter(
    prefix="/images",
    tags=["Import Images"]
)

MAX_DESCRIPTOR_BYTES = 100000 # 100 KB

class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, *args):
        return None

def read_descriptor(args):
    if args.descriptor_xml is not None:
        data = args.descriptor_xml.encode("utf-8")
    else:
        url = str(args.descriptor_url)
        request = Request(url, headers={"Accept": "application/xml, text/xml"}) 
        opener = build_opener(NoRedirects())

        try:
            with opener.open(request, timeout=30) as response:
                data = response.read(MAX_DESCRIPTOR_BYTES + 1)
        except:
            raise PortalException(400, "Could not fetch descriptor XML")

    if len(data) > MAX_DESCRIPTOR_BYTES:
        raise PortalException(400, "Descriptor XML is too large")

    try:
        root = ElementTree.fromstring(data)

        if root.tag != "image":
            raise PortalException(400, "Descriptor XML root must be <image>")
        
    except ElementTree.ParseError:
        raise PortalException(400, "Invalid descriptor XML")

    return ElementTree.tostring(root, encoding="utf-8")

@router.post("/imports", response_model=ImageImportResponse, status_code=status.HTTP_201_CREATED)
def import_image(args: ImageImport, current_user: Annotated[object, Depends(get_current_user)]):
    try:
        group = AccessCheck.ProjectGroup(args.project)
    except AccessCheck.NoSuchProject:
        raise PortalException(404, "No such project exist")

    if not group.AccessCheck(current_user, AccessCheck.TB_PROJECT_MAKEIMAGEID):
        raise PortalException(403, "Not enough permission")

    descriptor = read_descriptor(args)
    webtask = None

    try:
        with tempfile.TemporaryDirectory(prefix="portal-image-import-") as directory:
            path = os.path.join(directory, f"descriptor.xml?uuid={str(uuid4())}")

            with open(path, "xb") as stream:
                stream.write(descriptor)

            os.chmod(path, 0o644)
            os.chmod(directory, 0o755)

            webtask = WebTask.CreateAnonymous()

            command_args = [
                "webimage_import",
                "-R",
                "-t", str(webtask.task_id),
                "-z", str(args.base_version_uuid),
                "-u", current_user.uid,
                "-p", args.project
            ]
            if args.imagename is not None:
                command_args.extend(["-i", args.imagename])
            
            command_args.append("file://" + path)

            command = shlex.join(command_args)

            completed = SUEXEC(current_user, group, command)

            if completed.returncode != 0:
                LOG.error("External Image import failed for user=%s, project=%s, output=%s",
                        current_user.uid, args.project, completed.stdout.decode("utf-8", errors="replace"))

                raise PortalException(400, "External image import failed")

            webtask.Refresh()

            
            return ImageImportResponse(
                version_uuid=webtask["version_uuid"]
            )
    finally:
        if webtask is not None:
            webtask.Delete()