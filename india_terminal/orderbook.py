"""Paper fills from the order book a broker shows. The reference for rust/src/orderbook.rs.

`levels` is one side of the book, best price first: [[price, shares], ...]. The idea comes from pull request 6 by chethanchintu."""

SLIP = .002          # a buy goes at most this far above the best price


def walk(levels, shares, limit=None):
    """(shares bought or sold, their average price), taking no more than each level shows and nothing priced above `limit`."""
    left, value = shares, 0.0
    for price, size in levels:
        if left <= 0 or limit is not None and price > limit:
            break
        take = min(left, size)
        if take==shares:
            return shares,float(price)                     # one level has it all: exactly its price
        value += take*price
        left -= take
    done = shares-left
    return (done,value/done) if done else (0,None)


def sale(bids, shares):
    """The average price of selling everything now, or None without bids. What the book cannot take goes at its lowest bid."""
    if not bids:
        return None
    done,average = walk(bids,shares)
    return average if done==shares else (done*(average or 0)+(shares-done)*bids[-1][0])/shares
