begin;

-- Preserve existing top-level categories and unclassified (NULL) results.
update receipt_app.receipts
set tag = case
    when tag in (
        'Breakfast', 'Lunch', 'Dinner', 'Brunch', 'Late-night meal', 'Snack', 'Coffee',
        'Milk tea', 'Soft drinks', 'Alcohol', 'Fast food', 'Street food', 'Dining out',
        'Food delivery', 'Dessert'
    ) then 'Food & Drinks'
    when tag in (
        'Vegetables', 'Fruits', 'Meat', 'Seafood', 'Dairy', 'Eggs', 'Rice', 'Noodles',
        'Frozen food', 'Packaged food', 'Cooking ingredients', 'Drinking water'
    ) then 'Groceries'
    when tag in (
        'Fuel', 'Taxi', 'Ride-hailing', 'Bus', 'Train', 'Metro', 'Parking', 'Toll fees',
        'Vehicle maintenance', 'Vehicle repair', 'EV charging', 'Delivery fees', 'Shipping'
    ) then 'Transportation'
    when tag in (
        'Rent', 'Home maintenance', 'Home repair', 'Cleaning service', 'Home decoration',
        'Household supplies', 'Laundry'
    ) then 'Housing'
    when tag in (
        'Electricity', 'Water', 'Internet', 'Mobile data', 'Phone bills', 'Gas',
        'Waste collection'
    ) then 'Utilities'
    when tag in (
        'Clothing', 'Shoes', 'Accessories', 'Electronics', 'Gadgets', 'Jewelry',
        'Online shopping', 'Furniture', 'Household appliances'
    ) then 'Shopping'
    when tag in (
        'Medicine', 'Medical consultation', 'Dental care', 'Health checkup',
        'Medical tests', 'Medical equipment', 'Vitamins', 'Supplements', 'Hospital fees'
    ) then 'Healthcare'
    when tag in (
        'Tuition', 'Online courses', 'Certifications', 'Textbooks', 'Stationery',
        'Workshops', 'Language learning', 'Exam fees'
    ) then 'Education'
    when tag in (
        'Cinema', 'Gaming', 'Concerts', 'Karaoke', 'Nightlife', 'Events', 'Music', 'Books',
        'Hobbies'
    ) then 'Entertainment'
    when tag in (
        'Flights', 'Hotels', 'Accommodation', 'Tours', 'Attractions', 'Visa fees',
        'Souvenirs'
    ) then 'Travel'
    when tag in (
        'Cosmetics', 'Haircut', 'Skincare', 'Makeup', 'Hygiene products', 'Spa', 'Massage',
        'Beauty treatment', 'Perfume'
    ) then 'Personal Care'
    when tag in (
        'Gym membership', 'Sports equipment', 'Sportswear', 'Swimming', 'Yoga', 'Running',
        'Fitness classes', 'Personal training'
    ) then 'Fitness & Sports'
    when tag in (
        'Childcare', 'Baby products', 'Toys', 'School supplies', 'Family support',
        'Children''s clothing'
    ) then 'Family & Children'
    when tag in (
        'Pet food', 'Veterinary care', 'Pet grooming', 'Pet accessories', 'Pet medicine'
    ) then 'Pets'
    when tag in (
        'Birthday gifts', 'Wedding gifts', 'Celebration', 'Flowers', 'Donations', 'Charity',
        'Social gatherings'
    ) then 'Gifts & Donations'
    when tag = 'Travel insurance' then 'Insurance'
    when tag in (
        'Mortgage', 'Interest payments'
    ) then 'Financial Obligations'
    when tag in (
        'Streaming', 'AI tools', 'Software', 'Cloud computing', 'Web hosting',
        'Domain names', 'Digital storage', 'App subscriptions', 'Productivity tools'
    ) then 'Subscriptions'
    when tag in (
        'Office supplies', 'Coworking', 'Business meals', 'Business travel',
        'Professional services', 'Equipment'
    ) then 'Work & Business'
    when tag in (
        'Bank fees', 'Taxes', 'Service charges', 'Administrative services'
    ) then 'Taxes & Fees'
    else 'Other'
end
where tag not in (
    'Food & Drinks', 'Groceries', 'Transportation', 'Housing', 'Utilities', 'Shopping',
    'Healthcare', 'Education', 'Entertainment', 'Travel', 'Personal Care',
    'Fitness & Sports', 'Family & Children', 'Pets', 'Gifts & Donations', 'Insurance',
    'Financial Obligations', 'Subscriptions', 'Work & Business', 'Taxes & Fees', 'Other'
);

alter table receipt_app.receipts
    add constraint receipts_tag_category_check check (tag in (
        'Food & Drinks', 'Groceries', 'Transportation', 'Housing', 'Utilities', 'Shopping',
        'Healthcare', 'Education', 'Entertainment', 'Travel', 'Personal Care',
        'Fitness & Sports', 'Family & Children', 'Pets', 'Gifts & Donations', 'Insurance',
        'Financial Obligations', 'Subscriptions', 'Work & Business', 'Taxes & Fees', 'Other'
    ));

commit;
