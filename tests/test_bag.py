from brain.bag import EXPECT_S, GRACE_S, Bag


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_gifts_are_remembered_across_restarts(tmp_path):
    path = tmp_path / "keeps.json"
    Bag(path).keep(["diamond_sword", "bread"])
    bag = Bag(path)
    assert bag.mine == {"diamond_sword", "bread"}
    bag.release(["bread"])
    assert Bag(path).mine == {"diamond_sword"}


def test_items_settle_after_the_grace_period_and_expectations_expire():
    clock = Clock()
    bag = Bag(None, clock)
    assert bag.settled(["bread"]) == {"bread"}  # had it before starting
    assert bag.settled(["bread", "iron_axe"]) == {"bread"}
    clock.t += GRACE_S
    assert bag.settled(["iron_axe", "torch"]) == {"iron_axe"}
    assert bag.new_since(clock.t) == {"torch"}
    bag.expect("sword")
    assert bag.expected() == ("sword", clock.t)
    clock.t += EXPECT_S
    assert bag.expected() is None
