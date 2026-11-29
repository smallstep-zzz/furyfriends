# furyfriends-band

Claude의 입력창 위에 공유 퓨리오사 NPU 서버(FuryFriends)의 현황을 한 줄로 항상 보여주는 mod입니다. 누가 독점 중인지, 바로 사용 가능한지, 컴파일/NPU 서빙 중인지, 지금 시간대가 혼잡한지, 내 순위와 credit이 나옵니다. 모델을 호출하지 않고 10초마다 SSH로 서버의 `fury snapshot`만 읽으므로 토큰을 쓰지 않습니다.

먼저 저장소 루트에서 `python3 fury_setup.py`를 실행해 서버 설치와 `~/.furyfriends.json` 저장을 마쳐야 합니다. 설치는 `/plugin install furyfriends-band@furyfriends` 입니다. 자세한 내용은 저장소 루트의 README를 보세요.
