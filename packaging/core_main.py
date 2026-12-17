import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from second_mind.server import main
    main()

