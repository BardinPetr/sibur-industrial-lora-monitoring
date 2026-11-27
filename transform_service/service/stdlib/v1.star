def read_s16(word):
    return word - 65536 if word >= 32768 else word

def read_u32(words, order):
    first, second = words
    if order == "low_first":
        first, second = second, first
    return (first << 16) | second

def read_bit(word, index):
    return bool(word & (1 << index))
