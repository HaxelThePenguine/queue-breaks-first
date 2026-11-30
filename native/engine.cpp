#include <algorithm>
#include <array>
#include <bit>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <limits>
#include <map>
#include <memory>
#include <stdexcept>
#include <type_traits>
#include <unordered_map>
#include <vector>

#ifdef _WIN32
#define QB_EXPORT extern "C" __declspec(dllexport)
#else
#define QB_EXPORT extern "C" __attribute__((visibility("default")))
#endif

namespace {
using Value = std::int64_t;
using Wide = __uint128_t;
using Index = std::uint32_t;
constexpr Index unseen = std::numeric_limits<Index>::max();
constexpr Value no_price = std::numeric_limits<Value>::min();

enum Operation : std::uint32_t { submit, rest, cancel, replace };
enum Policy : std::uint32_t { gtc, ioc, fok, post_only };
enum Status : std::uint32_t { ok, duplicate, missing, over_cancel, crossing, invalid };

struct Command {
    Value id, price, quantity;
    std::uint32_t operation, flags;  // flags: side in bit 0, policy in bits 1 and above
};
struct Result {
    Value filled, remaining, resting;
    std::uint64_t trade_end;
    std::uint32_t status, padding;
};
struct Fill {
    Value maker, taker, price, quantity;
    std::uint32_t side, padding;
};
struct Row {
    Value id, price, quantity;
    std::uint64_t low, high;
    std::uint32_t side, padding;
};
static_assert(sizeof(Command) == 32 && sizeof(Result) == 40 &&
              sizeof(Fill) == 40 && sizeof(Row) == 48);

struct Level {
    Wide total = 0;
    Index head = 0, tail = 0;
};
struct Node {
    Value id, price, quantity;
    Index prev, next;
    unsigned side;
};

struct HashIds {
    std::unordered_map<Value, Index> entries;
    Index get(Value id) const {
        const auto it = entries.find(id);
        return it == entries.end() ? unseen : it->second;
    }
    void put(Value id, Index value) { entries.insert_or_assign(id, value); }
    template <class Visitor> void visit(Visitor visitor) const {
        for (const auto& [id, _] : entries) visitor(id);
    }
};

// Two array accesses for ordinary sequential IDs. Sparse or signed IDs retain
// the same lifetime uniqueness semantics through the hash table.
class PagedIds {
    static constexpr unsigned shift = 12;
    static constexpr unsigned page_size = 1u << shift;
    static constexpr unsigned page_count = 1u << 12;
    std::array<std::unique_ptr<Index[]>, page_count> pages{};
    HashIds sparse;

public:
    Index get(Value id) const {
        const auto key = static_cast<std::uint64_t>(id);
        const auto page = key >> shift;
        if (page >= page_count) return sparse.get(id);
        const auto& data = pages[page];
        return data ? data[key & (page_size - 1)] : unseen;
    }
    void put(Value id, Index value) {
        const auto key = static_cast<std::uint64_t>(id);
        const auto page = key >> shift;
        if (page >= page_count) {
            sparse.put(id, value);
            return;
        }
        auto& data = pages[page];
        if (!data) {
            data = std::make_unique_for_overwrite<Index[]>(page_size);
            std::fill_n(data.get(), page_size, unseen);
        }
        data[key & (page_size - 1)] = value;
    }
    template <class Visitor> void visit(Visitor visitor) const {
        for (unsigned page = 0; page < page_count; ++page) {
            if (!pages[page]) continue;
            for (unsigned i = 0; i < page_size; ++i)
                if (pages[page][i] != unseen) visitor((page << shift) + i);
        }
        sparse.visit(visitor);
    }
};

// Signed keys let both sides walk in the same direction. Prices are positive,
// so INT64_MIN is available as an empty sentinel.
struct TreeLevels {
    std::map<Value, Level> levels;
    Level& get(Value key) { return levels.find(key)->second; }
    Level& insert(Value key) { return levels.try_emplace(key).first->second; }
    void erase(Value key) { levels.erase(key); }
    Value best() const { return levels.empty() ? no_price : levels.rbegin()->first; }
    Value below(Value key) const {
        const auto next = levels.lower_bound(key);
        return next == levels.begin() ? no_price : std::prev(next)->first;
    }
};

// Each 64-bit bitmap word tracks 64 ticks. A two-tier summary skips whole
// runs of empty words. Out-of-window prices participate through an ordered map.
class BitmapLevels {
    static constexpr unsigned width = 16'384, word_bits = 64;
    static constexpr unsigned word_count = width / word_bits, groups = word_count / word_bits;
    std::unique_ptr<Level[]> levels;
    Value base = 0;
    alignas(64) std::array<std::uint64_t, word_count> words{};
    std::array<std::uint64_t, groups> summary{};
    std::uint64_t root = 0;
    Value dense_best = no_price;
    TreeLevels sparse;

    std::uint64_t offset(Value key) const {
        return static_cast<std::uint64_t>(key) - static_cast<std::uint64_t>(base);
    }
    static unsigned high(std::uint64_t word) { return std::bit_width(word) - 1; }
    static std::uint64_t mask_below(unsigned bit) { return (std::uint64_t{1} << bit) - 1; }
    static std::uint64_t bit(unsigned n) { return std::uint64_t{1} << (n % word_bits); }
    Value price(unsigned word, std::uint64_t bits) const {
        return base + static_cast<Value>(word * word_bits + high(bits));
    }
    Value below_dense(Value key) const {
        if (dense_best < key) return dense_best;
        if (key <= base) return no_price;
        const auto slot = static_cast<unsigned>(offset(key));
        unsigned word = slot / word_bits;
        const unsigned group = word / word_bits;
        if (const auto bits = words[word] & mask_below(slot % word_bits))
            return price(word, bits);
        if (const auto bits = summary[group] & mask_below(word % word_bits)) {
            word = group * word_bits + high(bits);
            return price(word, words[word]);
        }
        const auto lower = root & mask_below(group);
        if (lower == 0) return no_price;
        const auto group_below = high(lower);
        word = group_below * word_bits + high(summary[group_below]);
        return price(word, words[word]);
    }

public:
    Level& get(Value key) {
        const auto slot = offset(key);
        return key >= base && slot < width && levels ? levels[slot] : sparse.get(key);
    }
    Level& insert(Value key) {
        if (!levels) {
            levels = std::make_unique<Level[]>(width);
            base = std::max(key, no_price + width / 2) - width / 2;
        }
        const auto slot = offset(key);
        if (key < base || slot >= width) return sparse.insert(key);
        const unsigned word = static_cast<unsigned>(slot) / word_bits;
        const unsigned group = word / word_bits;
        words[word] |= bit(static_cast<unsigned>(slot));
        summary[group] |= bit(word);
        root |= bit(group);
        dense_best = std::max(dense_best, key);
        return levels[slot];
    }
    void erase(Value key) {
        const auto slot = offset(key);
        if (key < base || slot >= width || !levels) {
            sparse.erase(key);
            return;
        }
        const unsigned word = static_cast<unsigned>(slot) / word_bits;
        const unsigned group = word / word_bits;
        words[word] &= ~bit(static_cast<unsigned>(slot));
        if (words[word] == 0) {
            summary[group] &= ~bit(word);
            if (summary[group] == 0) root &= ~bit(group);
        }
        if (key == dense_best) dense_best = below_dense(key);
    }
    Value best() const { return std::max(dense_best, sparse.best()); }
    Value below(Value key) const { return std::max(below_dense(key), sparse.below(key)); }
};

class Book {
public:
    std::vector<Result> results;
    std::vector<Fill> fills;
    std::vector<Row> rows;
    bool failed = false;
    virtual ~Book() = default;
    virtual void run(const char*, std::size_t, std::uint64_t*) = 0;
    virtual void export_rows(unsigned, Value) = 0;
};

template <class Ladder, class Ids>
class Engine final : public Book {
    std::array<Ladder, 2> levels;
    Ids ids;
    std::vector<Node> nodes{Node{}};  // index zero means no node
    Index free_head = 0;

    static Value key(unsigned side, Value price) { return side ? -price : price; }

    void add(Value id, unsigned side, Value price, Value size) {
        Level& level = levels[side].insert(key(side, price));
        Index pos = free_head;
        if (pos) {
            free_head = nodes[pos].next;
            nodes[pos] = {id, price, size, level.tail, 0, side};
        } else {
            if (nodes.size() >= unseen) throw std::length_error("order arena");
            pos = static_cast<Index>(nodes.size());
            nodes.push_back({id, price, size, level.tail, 0, side});
        }
        if (level.tail) nodes[level.tail].next = pos;
        else level.head = pos;
        level.tail = pos;
        level.total += static_cast<Wide>(size);
        ids.put(id, pos);
    }

    void unlink(Index pos, Level& level) {
        Node& node = nodes[pos];
        if (node.prev) nodes[node.prev].next = node.next;
        else level.head = node.next;
        if (node.next) nodes[node.next].prev = node.prev;
        else level.tail = node.prev;
        ids.put(node.id, 0);
        node.next = free_head;
        free_head = pos;
    }

    void reduce(Index pos, Value qty) {
        Node& node = nodes[pos];
        auto& book = levels[node.side];
        const Value price_key = key(node.side, node.price);
        auto& level = book.get(price_key);
        node.quantity -= qty;
        level.total -= static_cast<Wide>(qty);
        if (node.quantity) return;
        unlink(pos, level);
        if (level.head == 0) book.erase(price_key);
    }

    template <unsigned Side>
    Result match(Value id, Value price, Value qty, unsigned policy) {
        constexpr unsigned Maker = 1 - Side;
        auto& opposite = levels[Maker];
        auto best = opposite.best();
        const Value limit = price ? key(Maker, price) : no_price + 1;
        if (policy == post_only && best >= limit) return status(crossing);
        // A live remainder overwrites the marker after matching. Rejected FOK
        // still consumes its ID, as in the Python engine.
        ids.put(id, 0);
        if (policy == fok) {
            Wide needed = static_cast<Wide>(qty);
            for (auto k = best; k >= limit; k = opposite.below(k)) {
                const Wide available = opposite.get(k).total;
                if (available >= needed) {
                    needed = 0;
                    break;
                }
                needed -= available;
            }
            if (needed) return {0, qty, 0, fills.size(), ok, 0};
        }
        Value remaining = qty;
        while (remaining && best >= limit) {
            auto& level = opposite.get(best);
            const Value maker_price = key(Maker, best);
            const Value before = remaining;
            if constexpr (std::is_same_v<Ids, PagedIds>) {
                // A partially filled head stays in place. Resolve this common
                // case before entering the removal loop.
                Node& head = nodes[level.head];
                if (remaining < head.quantity) {
                    head.quantity -= remaining;
                    level.total -= static_cast<Wide>(remaining);
                    fills.push_back({head.id, id, maker_price, remaining, Maker, 0});
                    remaining = 0;
                    break;
                }
            }
            while (remaining && level.head) {
                const Index pos = level.head;
                Node& node = nodes[pos];
                const Value taken = std::min(node.quantity, remaining);
                fills.push_back({node.id, id, maker_price, taken, Maker, 0});
                remaining -= taken;
                node.quantity -= taken;
                if (node.quantity == 0) unlink(pos, level);
            }
            level.total -= static_cast<Wide>(before - remaining);
            if (!level.head) {
                opposite.erase(best);
                best = opposite.best();
            }
        }
        const Value resting = price && (policy == gtc || policy == post_only) ? remaining : 0;
        if (resting) add(id, Side, price, resting);
        return {qty - remaining, remaining, resting, fills.size(), ok, 0};
    }
    Result status(Status value) const { return {0, 0, 0, fills.size(), value, 0}; }

    Result process(const Command& command) {
        const auto [id, price, qty, op, flags] = command;
        const unsigned side = flags & 1, policy = flags >> 1;
        if (op > replace || price < 0 || qty < 0 || (op != cancel && qty == 0))
            return status(invalid);
        const Index pos = ids.get(id);
        if (op == submit || op == rest) {
            if (pos != unseen) return status(duplicate);
            if (op == rest) {
                if (!price) return status(invalid);
                add(id, side, price, qty);
                return status(ok);
            }
            if (policy > post_only || (!price && policy >= fok)) return status(invalid);
            return side ? match<1>(id, price, qty, policy) : match<0>(id, price, qty, policy);
        }
        if (pos == unseen || pos == 0) return status(missing);
        const Node old = nodes[pos];
        if (op == cancel) {
            const Value removed = qty ? qty : old.quantity;
            if (removed > old.quantity) return status(over_cancel);
            reduce(pos, removed);
            return {removed, 0, 0, fills.size(), ok, 0};
        }
        const Value new_price = price ? price : old.price;
        if (new_price == old.price && qty <= old.quantity) {
            reduce(pos, old.quantity - qty);
            return {0, qty, qty, fills.size(), ok, 0};
        }
        reduce(pos, old.quantity);
        return old.side ? match<1>(id, new_price, qty, gtc) : match<0>(id, new_price, qty, gtc);
    }

    template <bool Timed>
    void run_commands(const char* commands, std::size_t count, std::uint64_t* times) {
        using Clock = std::chrono::steady_clock;
        std::size_t i = 0;
#ifdef QB_UNROLL
        if constexpr (!Timed && std::is_same_v<Ids, PagedIds>) {
            for (; count - i >= 2; i += 2) {
                Command first, second;
                std::memcpy(&first, commands + i * sizeof(Command), sizeof(Command));
                std::memcpy(&second, commands + (i + 1) * sizeof(Command), sizeof(Command));
                results[i] = process(first);
                results[i + 1] = process(second);
            }
        }
#endif
        for (; i < count; ++i) {
#ifdef QB_PREFETCH
            if constexpr (std::is_same_v<Ids, PagedIds>) {
                if (count - i > 8) __builtin_prefetch(commands + (i + 8) * sizeof(Command), 0, 1);
            }
#endif
            Command command;
            std::memcpy(&command, commands + i * sizeof(Command), sizeof(Command));
            if constexpr (Timed) {
                const auto start = Clock::now();
                results[i] = process(command);
                times[i] = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start).count();
            } else {
                results[i] = process(command);
            }
        }
    }

public:
    void run(const char* commands, std::size_t count, std::uint64_t* times) override {
        results.resize(count);
        fills.clear();
        if (times) run_commands<true>(commands, count, times);
        else run_commands<false>(commands, count, nullptr);
    }
    void export_rows(unsigned kind, Value argument) override {
        rows.clear();
        if (kind == 2) {
            ids.visit([this](Value id) { rows.push_back({id, 0, 0, 0, 0, 0, 0}); });
            return;
        }
        if (kind == 3) {
            const Index pos = ids.get(argument);
            if (pos != unseen && pos) {
                const Node& n = nodes[pos];
                rows.push_back({n.id, n.price, n.quantity, 0, 0, n.side, 0});
            }
            return;
        }
        for (unsigned side = 0; side < 2; ++side) {
            auto& ladder = levels[side];
            Value count = 0;
            for (Value k = ladder.best(); k != no_price && (argument < 0 || count < argument);
                 k = ladder.below(k), ++count) {
                const Level& level = ladder.get(k);
                if (kind == 0) {
                    rows.push_back({0, key(side, k), 0, static_cast<std::uint64_t>(level.total),
                                    static_cast<std::uint64_t>(level.total >> 64), side, 0});
                } else {
                    for (Index i = level.head; i; i = nodes[i].next) {
                        const Node& n = nodes[i];
                        rows.push_back({n.id, n.price, n.quantity, 0, 0, side, 0});
                    }
                }
            }
        }
    }
};
}  // namespace

QB_EXPORT Book* qb_create(unsigned version) noexcept {
    try {
        if (version == 7) return new Engine<TreeLevels, HashIds>();
        if (version == 8) return new Engine<BitmapLevels, PagedIds>();
    } catch (...) {}
    return nullptr;
}
QB_EXPORT void qb_destroy(Book* book) noexcept { delete book; }
QB_EXPORT int qb_run(Book* book, const char* commands, std::size_t count, std::uint64_t* times) noexcept {
    if (book->failed) return -1;
    try {
        book->run(commands, count, times);
        return 0;
    } catch (...) {
        book->failed = true;
        return -1;
    }
}
QB_EXPORT const Result* qb_results(const Book* book) noexcept { return book->results.data(); }
QB_EXPORT const Fill* qb_fills(const Book* book) noexcept { return book->fills.data(); }
QB_EXPORT std::size_t qb_fill_count(const Book* book) noexcept { return book->fills.size(); }
QB_EXPORT int qb_export_rows(Book* book, unsigned kind, Value argument) noexcept {
    if (book->failed) return -1;
    try {
        book->export_rows(kind, argument);
        return 0;
    } catch (...) { return -1; }
}
QB_EXPORT const Row* qb_rows(const Book* book) noexcept { return book->rows.data(); }
QB_EXPORT std::size_t qb_row_count(const Book* book) noexcept { return book->rows.size(); }
