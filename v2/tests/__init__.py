# 테스트가 이 컴퓨터에 실제로 둔 아마존 쿠키 파일(~/.config/beautyscope/amazon-cookies.txt)을 읽지 않게 한다.
import os

os.environ.pop("BEAUTYSCOPE_AMAZON_COOKIES", None)
from beautyscope.sites.amazon import Amazon  # noqa: E402

Amazon.DEFAULT_COOKIE_FILE = "/nonexistent/beautyscope-test/amazon-cookies.txt"
