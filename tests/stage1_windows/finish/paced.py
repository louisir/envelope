"""Repeat the exact v10 failure windows using v11 clients."""
from catchup import main
from lagged import lagged


def paced(b):
    lagged(b)


if __name__=='__main__':main(paced)
