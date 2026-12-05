def main() -> None:
    from blackbird.live.config import LiveConfig
    from blackbird.live.feeds import AutoFeed
    from blackbird.lifecycle import BlackBird
    config = LiveConfig.from_env()
    feed = AutoFeed(config)
    bb = BlackBird(config, feed)
    bb.run()

if __name__ == "__main__":
    main()
