import sys

if __name__ == "__main__":
    # 윈도우 업데이트: 받은 새 버전이 '바꿔 끼우기' 일만 하고 끝난다 (Qt 를 불러오지 않음)
    if len(sys.argv) >= 4 and sys.argv[1] == "--apply-update":
        from classplayer.update_apply import main as apply_main
        sys.exit(apply_main(sys.argv[2:]))
    # 통영상 탐색기: 플레이어와 따로 도는 창 (썸네일 수백 장을 만들어도 재생이 끊기지 않게)
    if len(sys.argv) >= 2 and sys.argv[1] == "--explorer":
        from classplayer.explorer.app import main as explorer_main
        sys.exit(explorer_main(sys.argv[1:]))
    from classplayer.app import main
    main()
